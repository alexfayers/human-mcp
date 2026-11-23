import itertools
import secrets
import shutil
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from pathlib import Path
from typing import Any, Literal, NamedTuple, get_args

import anyio
from pydantic import TypeAdapter
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    ColumnElement,
    Connection,
    Enum,
    ForeignKey,
    String,
    Table,
    case,
    column,
    create_engine,
    delete,
    event,
    func,
    inspect,
    or_,
    select,
    table,
    type_coerce,
    update,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.hybrid import hybrid_method, hybrid_property
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    mapped_column,
    relationship,
    sessionmaker,
)
from sqlalchemy.schema import CreateTable

from human_mcp.models import (
    Alert,
    Answer,
    Author,
    Capabilities,
    Capability,
    DeclineKind,
    FormField,
    InboxTask,
    OpenStatus,
    Pending,
    PrDoneWhen,
    Status,
    Task,
    TaskChanges,
    TaskRequest,
    Urgency,
    WithHuman,
    capability_id,
)

SECONDS_PER_HOUR = 3600
FORM = TypeAdapter(list[FormField])
ORPHANED_SECONDS = 5 * 60
PROGRESS_SECONDS = 15
WaitProgress = Callable[[float], Awaitable[None]]
RECENT_SECONDS = 24 * SECONDS_PER_HOUR


class Record(DeclarativeBase):
    type_annotation_map = {
        bool: Boolean(create_constraint=True),
        Literal: Enum(native_enum=False, create_constraint=True),
    }


class CapabilityRecord(Record):
    __tablename__ = "capabilities"

    id: Mapped[str] = mapped_column(primary_key=True)
    human: Mapped[str]
    summary: Mapped[str]
    can: Mapped[bool]
    created_at: Mapped[float]
    notes: Mapped[str] = mapped_column(default="")
    required: Mapped[list[str]] = mapped_column(JSON, default=list)


class GroupRecord(Record):
    __tablename__ = "task_groups"

    id: Mapped[str] = mapped_column(primary_key=True)
    title: Mapped[str]
    as_answered: Mapped[bool]
    tasks: Mapped[list["TaskRecord"]] = relationship(
        back_populates="group", order_by="TaskRecord.number"
    )


class MessageRecord(Record):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[str] = mapped_column(ForeignKey("tasks.id"))
    author: Mapped[Author]
    text: Mapped[str]
    created_at: Mapped[float]


class TaskRecord(Record):
    __tablename__ = "tasks"

    number: Mapped[int] = mapped_column(primary_key=True)
    id: Mapped[str] = mapped_column(unique=True)
    human: Mapped[str]
    capability: Mapped[str] = mapped_column(default="")
    title: Mapped[str]
    steps: Mapped[str]
    needed: Mapped[str]
    why: Mapped[str | None]
    urgency: Mapped[Urgency]
    agent: Mapped[str | None]
    cwd: Mapped[str | None]
    session: Mapped[str | None]
    session_label: Mapped[str | None]
    status: Mapped[Status]
    decline_kind: Mapped[DeclineKind | None]
    result_text: Mapped[str | None]
    created_at: Mapped[float]
    updated_at: Mapped[float]
    expires_at: Mapped[float]
    last_waited_at: Mapped[float | None]
    agent_read_at: Mapped[float | None]
    notified_at: Mapped[float | None]
    fields: Mapped[list[Any]] = mapped_column(JSON, default=list)
    answers: Mapped[dict[str, Answer] | None] = mapped_column(JSON(none_as_null=True))
    group_id: Mapped[str | None] = mapped_column(ForeignKey("task_groups.id"))
    after: Mapped[str | None]
    pr: Mapped[str | None]
    pr_done_when: Mapped[PrDoneWhen | None]

    group: Mapped[GroupRecord | None] = relationship(back_populates="tasks")
    messages: Mapped[list[MessageRecord]] = relationship(order_by=MessageRecord.id)

    @hybrid_property
    def open(self) -> bool:
        return self.status in get_args(OpenStatus)

    @open.inplace.expression
    @classmethod
    def _open_expression(cls) -> ColumnElement[bool]:
        return cls.status.in_(get_args(OpenStatus))

    @property
    def queue(self) -> tuple[bool, str]:
        return self.open, capability_id(self.capability)

    @property
    def needs_agent(self) -> bool:
        return self.status not in get_args(WithHuman)

    @hybrid_property
    def unread(self) -> bool:
        return self.agent_read_at is None or self.agent_read_at < self.updated_at

    @unread.inplace.expression
    @classmethod
    def _unread_expression(cls) -> ColumnElement[bool]:
        return cls.agent_read_at.is_(None) | (cls.agent_read_at < cls.updated_at)

    @hybrid_method
    def orphaned(self, cutoff: float) -> bool:
        if self.status == "needs_info":
            return self.unread and self.updated_at < cutoff
        waited = self.last_waited_at or self.created_at
        return self.status in get_args(WithHuman) and waited < cutoff

    @orphaned.expression
    @classmethod
    def _orphaned_expression(cls, cutoff: float) -> ColumnElement[bool]:
        waited = func.coalesce(cls.last_waited_at, cls.created_at)
        return ((cls.status == "needs_info") & cls.unread & (cls.updated_at < cutoff)) | (
            cls.status.in_(get_args(WithHuman)) & (waited < cutoff)
        )

    @property
    def question_read(self) -> bool:
        asked = [message.created_at for message in self.messages if message.author == "human"]
        return (
            self.status == "needs_info"
            and self.agent_read_at is not None
            and bool(asked)
            and self.agent_read_at >= max(asked)
        )

    @property
    def group_title(self) -> str | None:
        return self.group.title if self.group else None

    @property
    def group_position(self) -> int:
        return self.group.tasks.index(self) + 1 if self.group else 0

    @property
    def group_size(self) -> int:
        return len(self.group.tasks) if self.group else 0


EARLIER = aliased(TaskRecord, name="earlier")
FOLLOWS_EARLIER = or_(TaskRecord.after == EARLIER.id, TaskRecord.after == EARLIER.group_id)
UNDONE = (EARLIER.status != "done") & ~EARLIER.open
RENAMED_OUTCOMES: dict[tuple[object, object], dict[str, str]] = {
    ("failed", None): {"status": "declined", "decline_kind": "cannot"},
    ("declined", "too_much_effort"): {"decline_kind": "not_now"},
}
SQLITE_MASTER = table("sqlite_master", column("name", String), column("sql", String))


def task_or_member(task_id: str) -> ColumnElement[bool]:
    return or_(TaskRecord.id == task_id, TaskRecord.group_id == task_id)


class WatchedPr(NamedTuple):
    task_id: str
    pr: str
    done_when: PrDoneWhen
    created_at: float


class Upload(NamedTuple):
    name: str
    data: bytes
    field: str | None = None


def save_file(folder: Path, name: str, data: bytes) -> Path:
    safe = Path(Path(name.replace("\0", "")).name.lstrip(".") or "attachment")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / safe
    for copy in itertools.count(2):
        if not path.exists():
            break
        path = folder / f"{safe.stem}-{copy}{safe.suffix}"
    path.write_bytes(data)
    return path


GROUP_RANK: tuple[OpenStatus, ...] = ("needs_info", "pending", "waiting")


def group_status(tasks: list[Task]) -> Status:
    statuses = {task.status for task in tasks}
    return next((status for status in GROUP_RANK if status in statuses), "done")


def use_wal_and_foreign_keys(connection: Any, _: Any) -> None:
    connection.execute("PRAGMA journal_mode = WAL")
    connection.execute("PRAGMA foreign_keys = ON")


def as_stored(column: Column[Any]) -> ColumnElement[Any]:
    return (
        type_coerce(column, String).label(column.name) if isinstance(column.type, Enum) else column
    )


def upgraded(row: dict[str, Any]) -> dict[str, Any]:
    renamed = RENAMED_OUTCOMES.get((row.get("status"), row.get("decline_kind")), {})
    if "status" in row and "notified_at" not in row:
        renamed = renamed | {"notified_at": row["updated_at"]}
    return row | renamed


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
        engine = create_engine(
            f"sqlite:///{data_dir / 'human.db'}", connect_args={"check_same_thread": False}
        )
        event.listen(engine, "connect", use_wal_and_foreign_keys)
        self._sessions = sessionmaker(engine, expire_on_commit=False)
        self._migrate()

    def claim_orphans(self, cwd: str | None, session: str, session_label: str | None) -> None:
        task_or_group = func.coalesce(TaskRecord.group_id, TaskRecord.id)
        orphans = select(task_or_group).where(
            TaskRecord.human == self.human,
            TaskRecord.cwd == cwd,
            TaskRecord.open,
            TaskRecord.session.is_distinct_from(session),
            TaskRecord.orphaned(self._clock() - ORPHANED_SECONDS),
        )
        self._update(
            task_or_group.in_(orphans), settle=True, session=session, session_label=session_label
        )

    def capabilities(self, cwd: str | None = None, session: str | None = None) -> Capabilities:
        return Capabilities(
            human=self.human,
            can=self._capabilities(can=True),
            cannot=self._capabilities(can=False),
            pending=self._pending(cwd, session),
        )

    def save_capability(self, summary: str, *, can: bool) -> None:
        upsert = insert(CapabilityRecord).values(
            id=capability_id(summary),
            human=self.human,
            summary=summary,
            can=can,
            created_at=self._clock(),
        )
        with self._sessions.begin() as session:
            session.execute(
                upsert.on_conflict_do_update(
                    index_elements=[CapabilityRecord.id],
                    set_={"summary": upsert.excluded.summary, "can": upsert.excluded.can},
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
            self._settle(session)
            saved = {
                saved_id: required
                for saved_id, required in session.execute(
                    select(CapabilityRecord.id, CapabilityRecord.required).where(
                        CapabilityRecord.human == self.human
                    )
                )
            }
            tasks = session.scalars(
                select(TaskRecord)
                .where(
                    TaskRecord.human == self.human,
                    TaskRecord.status != "waiting",
                    TaskRecord.open | (TaskRecord.updated_at > now - RECENT_SECONDS),
                )
                .order_by(TaskRecord.created_at, TaskRecord.number)
            ).all()
            first_created: dict[tuple[bool, str], float] = {}
            for task in tasks:
                first_created.setdefault(task.queue, task.created_at)
            return [
                self._model(
                    InboxTask,
                    task,
                    follows=task.after and self._task(session, task.after),
                    capability_saved=capability_id(task.capability) in saved,
                    capability_required=saved.get(capability_id(task.capability), []),
                    age_seconds=now - task.created_at,
                    agent_waiting=not task.orphaned(now - ORPHANED_SECONDS),
                )
                for task in sorted(
                    tasks,
                    key=lambda task: first_created[task.queue],
                )
            ]

    def take_alert(self, batch_seconds: float) -> Alert | None:
        now = self._clock()
        mine = TaskRecord.human == self.human
        with self._sessions.begin() as session:
            self._settle(session)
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
            self._settle(session)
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
            self._settle(session)
            return self._task(session, task_id)

    def form(self, task_id: str) -> tuple[list[FormField], str]:
        with self._sessions.begin() as session:
            row = session.execute(
                select(TaskRecord.fields, TaskRecord.needed).where(TaskRecord.id == task_id)
            ).first()
        return ([], "") if row is None else (FORM.validate_python(row.fields), row.needed)

    def mark_read(self, task_id: str) -> None:
        self._update(task_or_member(task_id), agent_read_at=self._clock())

    def unread(self, task_id: str) -> bool:
        with self._sessions.begin() as session:
            tasks = session.scalars(select(TaskRecord).where(task_or_member(task_id)))
            return any(task.unread for task in tasks)

    async def wait_until_needs_agent(
        self, task_id: str, seconds: float, progress: WaitProgress | None = None
    ) -> Task | None:
        start = tick = self._clock()
        self._update(task_or_member(task_id), last_waited_at=start)
        while (task := self.task(task_id)) and not task.needs_agent:
            now = self._clock()
            if now >= start + seconds:
                break
            if now >= tick + PROGRESS_SECONDS:
                tick = now
                self._update(task_or_member(task_id), last_waited_at=now)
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
        field_files: dict[str, list[str]] = {}
        for upload in files:
            path = save_file(folder, upload.name, upload.data)
            if upload.field:
                field_files.setdefault(upload.field, []).append(str(path))
        closed = self._close(
            task_id, "done", text, answers=None if answers is None else answers | field_files
        )
        if not closed:
            shutil.rmtree(folder, ignore_errors=True)
        return closed

    def decline(self, task_id: str, kind: DeclineKind, reason: str) -> bool:
        return self._close(task_id, "declined", reason, kind)

    def cancel(self, task_id: str) -> bool:
        closed = self._close(task_id, "cancelled", None)
        self.mark_read(task_id)
        return closed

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
            self._settle(session)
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

    def _model[T: Task](
        self, model: type[T], record: TaskRecord | GroupRecord, **details: Any
    ) -> T:
        attributes = {
            name: getattr(record, name) for name in model.model_fields if hasattr(record, name)
        }
        files = sorted(map(str, (self._files / record.id).glob("*")))
        return model.model_validate(attributes | {"files": files} | details, from_attributes=True)

    def _task(self, session: Session, task_id: str) -> Task | None:
        task = session.scalar(select(TaskRecord).where(TaskRecord.id == task_id))
        return self._group(session, task_id) if task is None else self._model(Task, task)

    def _group(self, session: Session, group_id: str) -> Task | None:
        group = session.get(GroupRecord, group_id)
        if group is None:
            return None
        tasks = [self._model(Task, task) for task in group.tasks]
        needs_agent = not any(task.open for task in group.tasks) or any(
            task.needs_agent
            and (task.status == "needs_info" or (group.as_answered and task.unread))
            for task in group.tasks
        )
        return self._model(
            Task, group, status=group_status(tasks), needs_agent=needs_agent, tasks=tasks
        )

    def _capabilities(self, *, can: bool) -> list[Capability]:
        with self._sessions.begin() as session:
            capabilities = session.scalars(
                select(CapabilityRecord)
                .where(CapabilityRecord.human == self.human, CapabilityRecord.can == can)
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
            self._settle(session)
            return [Pending.model_validate(row._asdict()) for row in session.execute(query)]

    def _close(
        self,
        task_id: str,
        status: Status,
        result_text: str | None,
        decline_kind: DeclineKind | None = None,
        answers: dict[str, Answer] | None = None,
    ) -> bool:
        return self._update(
            task_or_member(task_id) & TaskRecord.open,
            settle=True,
            status=status,
            result_text=result_text,
            decline_kind=decline_kind,
            answers=answers,
            updated_at=self._clock(),
        )

    def _update(self, where: ColumnElement[bool], *, settle: bool = False, **values: Any) -> bool:
        with self._sessions.begin() as session:
            if settle:
                self._settle(session)
            updated = session.connection().execute(update(TaskRecord).where(where).values(values))
            return updated.rowcount > 0

    def _migrate(self) -> None:
        with self._sessions.begin() as session:
            connection = session.connection()
            stored = dict(session.execute(select(SQLITE_MASTER.c.name, SQLITE_MASTER.c.sql)).all())
            tables = Record.metadata.sorted_tables
            compiled = {
                table.name: str(CreateTable(table).compile(connection)).strip() for table in tables
            }
            if all(stored.get(name) == sql for name, sql in compiled.items()):
                return
            rows = {
                table.name: [
                    upgraded(row._asdict())
                    for row in session.execute(
                        select(
                            *(as_stored(table.c[name]) for name in self._columns(connection, table))
                        ).order_by(column("rowid"))
                    )
                ]
                for table in tables
                if table.name in stored
            }
            Record.metadata.drop_all(connection)
            Record.metadata.create_all(connection)
            for table in tables:
                if rows.get(table.name):
                    session.execute(table.insert(), rows[table.name])

    @staticmethod
    def _columns(connection: Connection, table: Table) -> list[str]:
        stored = {each["name"] for each in inspect(connection).get_columns(table.name)}
        return [each.name for each in table.c if each.name in stored]

    def _settle(self, session: Session) -> None:
        now = self._clock()
        session.execute(
            update(TaskRecord)
            .where(TaskRecord.open, TaskRecord.expires_at <= now)
            .values(status="expired", updated_at=now)
        )
        session.execute(
            update(TaskRecord)
            .where(
                TaskRecord.status == "waiting",
                ~select(EARLIER).where(FOLLOWS_EARLIER, EARLIER.status != "done").exists(),
            )
            .values(status="pending", updated_at=now)
        )
        while follow_ups := session.execute(
            select(TaskRecord, EARLIER)
            .join(EARLIER, FOLLOWS_EARLIER)
            .where(TaskRecord.status == "waiting", UNDONE)
            .order_by(EARLIER.number)
        ).all():
            first_undone: dict[TaskRecord, TaskRecord] = {}
            for task, earlier in follow_ups:
                first_undone.setdefault(task, earlier)
            for task, earlier in first_undone.items():
                task.status, task.updated_at = "cancelled", now
                task.result_text = (
                    f"Cancelled because the task it follows, {earlier.id}, is {earlier.status}."
                )
            session.flush()
