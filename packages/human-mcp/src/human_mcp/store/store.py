import secrets
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, Literal, NamedTuple

import anyio
from pydantic import TypeAdapter
from sqlalchemy import ColumnElement, case, delete, func, or_, select, update
from sqlalchemy.dialects.sqlite import insert

from human_mcp.models import (
    Alert,
    Answer,
    Author,
    Capabilities,
    Capability,
    DeclineKind,
    FormField,
    InboxTask,
    Pending,
    PrDoneWhen,
    Status,
    Task,
    TaskChanges,
    TaskRequest,
    capability_id,
)
from human_mcp.store.files import Attachments, Upload, save_uploads
from human_mcp.store.migrate import open_database
from human_mcp.store.records import (
    GROUP_RANK,
    WITH_DETAILS,
    CapabilityRecord,
    GroupRecord,
    MessageRecord,
    TaskRecord,
    load_task,
    load_tasks,
    settle,
    task_or_member,
    to_model,
)

SECONDS_PER_HOUR = 3600
FORM = TypeAdapter(list[FormField])
ORPHANED_SECONDS = 5 * 60
PROGRESS_SECONDS = 15
WaitProgress = Callable[[float], Awaitable[None]]
RECENT_SECONDS = 24 * SECONDS_PER_HOUR


class WatchedPr(NamedTuple):
    task_id: str
    pr: str
    done_when: PrDoneWhen
    created_at: float


class Store:
    def __init__(
        self,
        data_dir: Path,
        human: str,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = anyio.sleep,
        poll_seconds: float = 1,
    ) -> None:
        self.human = human
        self._clock = clock
        self._sleep = sleep
        self._poll_seconds = poll_seconds
        self._files = data_dir / "files"
        self._sessions = open_database(data_dir / "human.db")

    def claim_orphans(self, cwd: str | None, session: str, session_label: str | None) -> None:
        task_or_group = func.coalesce(TaskRecord.group_id, TaskRecord.id)
        orphans = select(task_or_group).where(
            TaskRecord.human == self.human,
            TaskRecord.cwd == cwd,
            TaskRecord.open,
            TaskRecord.session.is_distinct_from(session),
            TaskRecord.orphaned(self._clock() - ORPHANED_SECONDS),
        )
        self._update(task_or_group.in_(orphans), session=session, session_label=session_label)

    def capabilities(self, cwd: str | None = None, session: str | None = None) -> Capabilities:
        return Capabilities(
            human=self.human,
            can=self._capabilities(can=True),
            cannot=self._capabilities(can=False),
            agent_can=self._capabilities(can=False, agent_can=True),
            pending=self._pending(cwd, session),
        )

    def save_capability(self, summary: str, *, can: bool, agent_can: bool = False) -> None:
        upsert = insert(CapabilityRecord).values(
            id=capability_id(summary),
            human=self.human,
            summary=summary,
            can=can,
            agent_can=agent_can,
            created_at=self._clock(),
        )
        with self._sessions.begin() as session:
            session.execute(
                upsert.on_conflict_do_update(
                    index_elements=[CapabilityRecord.id],
                    set_={
                        "summary": upsert.excluded.summary,
                        "can": upsert.excluded.can,
                        "agent_can": upsert.excluded.agent_can,
                    },
                )
            )

    def update_capability(self, capability_id: str, **changes: str | list[str]) -> None:
        with self._sessions.begin() as session:
            session.execute(
                update(CapabilityRecord)
                .where(CapabilityRecord.id == capability_id)
                .values(**changes)
            )

    def remove_capability(self, capability_id: str) -> None:
        with self._sessions.begin() as session:
            session.execute(delete(CapabilityRecord).where(CapabilityRecord.id == capability_id))

    def remember(self, task_id: str) -> None:
        with self._sessions.begin() as session:
            task = session.scalar(
                select(TaskRecord).where(
                    TaskRecord.id == task_id,
                    or_(TaskRecord.status == "done", TaskRecord.decline_kind == "cannot"),
                )
            )
        if task:
            self.save_capability(task.capability, can=task.status == "done")

    def confirm_agent_can(self, task_id: str) -> bool:
        with self._sessions.begin() as session:
            task = session.scalar(
                select(TaskRecord).where(
                    TaskRecord.id == task_id,
                    TaskRecord.human == self.human,
                    TaskRecord.decline_kind == "agent_can",
                )
            )
        if task:
            self.save_capability(task.capability, can=False, agent_can=True)
        return task is not None

    def request(self, request: TaskRequest, ttl_hours: float) -> str:
        task = self._record(request, ttl_hours)
        with self._sessions.begin() as session:
            session.add(task)
        return task.id

    def request_group(
        self, title: str, requests: list[TaskRequest], ttl_hours: float, *, as_answered: bool
    ) -> tuple[str, list[str]]:
        tasks = [self._record(request, ttl_hours) for request in requests]
        group_id = secrets.token_urlsafe(16)
        with self._sessions.begin() as session:
            session.add(GroupRecord(id=group_id, title=title, as_answered=as_answered, tasks=tasks))
        return group_id, [task.id for task in tasks]

    def inbox(self) -> list[InboxTask]:
        now = self._clock()
        with self._sessions.begin() as session:
            settle(session, self._clock())
            saved = dict(
                session.execute(
                    select(CapabilityRecord.id, CapabilityRecord.required).where(
                        CapabilityRecord.human == self.human
                    )
                ).all()
            )
            tasks = session.scalars(
                select(TaskRecord)
                .where(
                    TaskRecord.human == self.human,
                    TaskRecord.status != "waiting",
                    TaskRecord.open | (TaskRecord.updated_at > now - RECENT_SECONDS),
                )
                .order_by(TaskRecord.created_at, TaskRecord.number)
                .options(*WITH_DETAILS)
            ).all()
            files = Attachments.scan(self._files)
            follows = load_tasks(session, (task.after for task in tasks if task.after), files)
            first_created = {task.queue: task.created_at for task in reversed(tasks)}
            return [
                to_model(
                    InboxTask,
                    task,
                    files,
                    follows=follows.get(task.after) if task.after else None,
                    capability_saved=capability_id(task.capability) in saved,
                    capability_required=saved.get(capability_id(task.capability), []),
                    age_seconds=now - task.created_at,
                    agent_waiting=not task.orphaned(now - ORPHANED_SECONDS),
                )
                for task in sorted(tasks, key=lambda task: first_created[task.queue])
            ]

    def take_alert(self, batch_seconds: float) -> Alert | None:
        now = self._clock()
        mine = TaskRecord.human == self.human
        with self._sessions.begin() as session:
            settle(session, self._clock())
            last = session.scalar(select(func.max(TaskRecord.notified_at)).where(mine))
            if last is not None and last > now - batch_seconds:
                return None
            tasks = session.scalars(
                select(TaskRecord)
                .where(mine, TaskRecord.status == "pending", TaskRecord.notified_at.is_(None))
                .order_by(TaskRecord.number)
            ).all()
            units: dict[str, TaskRecord] = {}
            for task in tasks:
                task.notified_at = now
                units.setdefault(task.group_id or task.id, task)
            if not units:
                return None
            first, *more = units.values()
            title = first.group_title or first.title
            return Alert(title=f"{title} and {len(more)} more" if more else title, task_id=first.id)

    async def alerts(self, batch_seconds: Callable[[], float]) -> AsyncIterator[Alert]:
        while True:
            if alert := self.take_alert(batch_seconds()):
                yield alert
            await self._sleep(self._poll_seconds)

    def watched_prs(self) -> list[WatchedPr]:
        with self._sessions.begin() as session:
            settle(session, self._clock())
            rows = session.execute(
                select(
                    TaskRecord.id, TaskRecord.pr, TaskRecord.pr_done_when, TaskRecord.created_at
                ).where(
                    TaskRecord.human == self.human,
                    TaskRecord.pr.is_not(None),
                    TaskRecord.status.in_(["pending", "needs_info"]),
                )
            )
            return [
                WatchedPr(task_id, pr, done_when, created_at)
                for task_id, pr, done_when, created_at in rows
                if pr and done_when
            ]

    def close_by_pr(self, task_id: str, status: Literal["done", "cancelled"], text: str) -> bool:
        return self._close(task_id, status, f"Closed by itself: {text}")

    def task(self, task_id: str) -> Task | None:
        with self._sessions.begin() as session:
            settle(session, self._clock())
            return load_task(session, task_id, Attachments(self._files))

    def form(self, task_id: str) -> tuple[list[FormField], str]:
        with self._sessions.begin() as session:
            row = session.execute(
                select(TaskRecord.fields, TaskRecord.needed).where(TaskRecord.id == task_id)
            ).first()
        return ([], "") if row is None else (FORM.validate_python(row.fields), row.needed)

    def mark_read(self, task_id: str) -> None:
        self._update(task_or_member(task_id), agent_read_at=self._clock(), settling=False)

    def unread(self, task_id: str) -> bool:
        with self._sessions.begin() as session:
            tasks = session.scalars(select(TaskRecord).where(task_or_member(task_id)))
            return any(task.unread for task in tasks)

    async def wait_until_needs_agent(
        self, task_id: str, seconds: float, progress: WaitProgress | None = None
    ) -> Task | None:
        start = tick = self._clock()
        self._update(task_or_member(task_id), last_waited_at=start, settling=False)
        while (task := self.task(task_id)) and not task.needs_agent:
            now = self._clock()
            if now >= start + seconds:
                break
            if now >= tick + PROGRESS_SECONDS:
                tick = now
                self._update(task_or_member(task_id), last_waited_at=now, settling=False)
                if progress:
                    await progress(now - start)
            await self._sleep(
                min(self._poll_seconds, start + seconds - now, tick + PROGRESS_SECONDS - now)
            )
        return task

    def complete(
        self,
        task_id: str,
        text: str,
        files: Iterable[Upload] = (),
        answers: dict[str, Answer] | None = None,
    ) -> bool:
        folder = self._files / task_id
        field_files = save_uploads(folder, files)
        closed = self._close(
            task_id, "done", text, answers=None if answers is None else answers | field_files
        )
        if not closed:
            shutil.rmtree(folder, ignore_errors=True)
        return closed

    def decline(self, task_id: str, kind: DeclineKind, reason: str) -> bool:
        return self._close(task_id, "declined", reason, kind)

    def cancel(self, task_id: str) -> bool:
        return self._close(task_id, "cancelled", None, read=True)

    def ask(self, task_id: str, question: str) -> bool:
        return self._talk(task_id, "human", question, before="pending", after="needs_info")

    def reply(self, task_id: str, answer: str, changes: TaskChanges | None = None) -> bool:
        return self._talk(
            task_id, "agent", answer, before="needs_info", after="pending", changes=changes
        )

    def _talk(
        self,
        task_id: str,
        author: Author,
        text: str,
        *,
        before: Status,
        after: Status,
        changes: TaskChanges | None = None,
    ) -> bool:
        now = self._clock()
        with self._sessions.begin() as session:
            settle(session, self._clock())
            task = session.scalar(
                select(TaskRecord).where(TaskRecord.id == task_id, TaskRecord.status == before)
            )
            if task:
                if changes:
                    for name, value in changes.model_dump(mode="json", exclude_none=True).items():
                        setattr(task, name, value)
                task.status, task.updated_at = after, now
                task.messages.append(MessageRecord(author=author, text=text, created_at=now))
            return task is not None

    def _record(self, request: TaskRequest, ttl_hours: float) -> TaskRecord:
        now = self._clock()
        return TaskRecord(
            **request.model_dump(mode="json"),
            id=secrets.token_urlsafe(16),
            human=self.human,
            status="pending" if request.after is None else "waiting",
            created_at=now,
            updated_at=now,
            expires_at=now + ttl_hours * SECONDS_PER_HOUR,
        )

    def _capabilities(self, *, can: bool, agent_can: bool = False) -> list[Capability]:
        with self._sessions.begin() as session:
            capabilities = session.scalars(
                select(CapabilityRecord)
                .where(
                    CapabilityRecord.human == self.human,
                    CapabilityRecord.can == can,
                    CapabilityRecord.agent_can == agent_can,
                )
                .order_by(CapabilityRecord.id)
            )
            return [Capability.model_validate(each, from_attributes=True) for each in capabilities]

    def _pending(self, cwd: str | None, session_id: str | None) -> list[Pending]:
        task_or_group = func.coalesce(TaskRecord.group_id, TaskRecord.id)
        query = (
            select(
                task_or_group.label("id"),
                func.coalesce(GroupRecord.title, TaskRecord.title).label("title"),
                case(
                    *((func.max(TaskRecord.status == status), status) for status in GROUP_RANK)
                ).label("status"),
                func.max(TaskRecord.orphaned(self._clock() - ORPHANED_SECONDS)).label("orphaned"),
            )
            .outerjoin(TaskRecord.group)
            .where(TaskRecord.human == self.human, TaskRecord.cwd == cwd, TaskRecord.open)
            .group_by(task_or_group)
            .order_by(func.min(TaskRecord.created_at), func.min(TaskRecord.number))
        )
        if session_id is not None:
            query = query.where(TaskRecord.session == session_id)
        with self._sessions.begin() as session:
            settle(session, self._clock())
            return [Pending.model_validate(row._asdict()) for row in session.execute(query)]

    def _close(
        self,
        task_id: str,
        status: Status,
        result_text: str | None,
        decline_kind: DeclineKind | None = None,
        answers: dict[str, Answer] | None = None,
        *,
        read: bool = False,
    ) -> bool:
        now = self._clock()
        return self._update(
            task_or_member(task_id) & TaskRecord.open,
            status=status,
            result_text=result_text,
            decline_kind=decline_kind,
            answers=answers,
            updated_at=now,
            agent_read_at=now if read else TaskRecord.agent_read_at,
        )

    def _update(self, where: ColumnElement[bool], *, settling: bool = True, **values: Any) -> bool:
        with self._sessions.begin() as session:
            if settling:
                settle(session, self._clock())
            updated = session.connection().execute(update(TaskRecord).where(where).values(values))
            return updated.rowcount > 0
