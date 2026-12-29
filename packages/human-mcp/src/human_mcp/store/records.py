from collections.abc import Iterable
from typing import Any, Literal, get_args

from sqlalchemy import JSON, Boolean, ColumnElement, Enum, ForeignKey, func, or_, select, update
from sqlalchemy.ext.hybrid import hybrid_method, hybrid_property
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    aliased,
    mapped_column,
    relationship,
    selectinload,
)

from human_mcp.models import (
    Answer,
    Author,
    DeclineKind,
    OpenStatus,
    PrDoneWhen,
    Status,
    Task,
    Urgency,
    WithHuman,
    capability_id,
)
from human_mcp.store.files import Attachments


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
    agent_can: Mapped[bool] = mapped_column(default=False)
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


class SessionRecord(Record):
    __tablename__ = "sessions"

    id: Mapped[str] = mapped_column(primary_key=True)
    last_seen_at: Mapped[float]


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
    script: Mapped[str] = mapped_column(default="")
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
    def seen_messages(self) -> int:
        if self.agent_read_at is None:
            return 0
        return sum(message.created_at <= self.agent_read_at for message in self.messages)

    @property
    def question_read(self) -> bool:
        return self.status == "needs_info" and self.seen_messages == len(self.messages) > 0

    @property
    def group_title(self) -> str | None:
        return self.group.title if self.group else None

    @property
    def group_position(self) -> int:
        return self.group.tasks.index(self) + 1 if self.group else 0

    @property
    def group_size(self) -> int:
        return len(self.group.tasks) if self.group else 0


GROUP_RANK: tuple[OpenStatus, ...] = ("needs_info", "pending", "waiting")
EARLIER = aliased(TaskRecord, name="earlier")
FOLLOWS_EARLIER = or_(TaskRecord.after == EARLIER.id, TaskRecord.after == EARLIER.group_id)
UNDONE = (EARLIER.status != "done") & ~EARLIER.open
WITH_DETAILS = (
    selectinload(TaskRecord.messages),
    selectinload(TaskRecord.group).selectinload(GroupRecord.tasks),
)


def task_or_member(task_id: str) -> ColumnElement[bool]:
    return or_(TaskRecord.id == task_id, TaskRecord.group_id == task_id)


def group_status(tasks: list[Task]) -> Status:
    statuses = {task.status for task in tasks}
    return next((status for status in GROUP_RANK if status in statuses), "done")


def settle(session: Session, now: float) -> None:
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


def to_model[T: Task](
    model: type[T], record: TaskRecord | GroupRecord, files: Attachments, **details: Any
) -> T:
    attributes = {
        name: getattr(record, name) for name in model.model_fields if hasattr(record, name)
    }
    details = {"files": files(record.id)} | details
    return model.model_validate(attributes | details, from_attributes=True)


def load_tasks(session: Session, ids: Iterable[str], files: Attachments) -> dict[str, Task]:
    wanted = set(ids)
    tasks = session.scalars(
        select(TaskRecord)
        .where(TaskRecord.id.in_(wanted))
        .options(selectinload(TaskRecord.messages))
    ).all()
    groups = session.scalars(
        select(GroupRecord)
        .where(GroupRecord.id.in_(wanted - {task.id for task in tasks}))
        .options(selectinload(GroupRecord.tasks).selectinload(TaskRecord.messages))
    ).all()
    return {task.id: to_model(Task, task, files) for task in tasks} | {
        group.id: group_model(group, files) for group in groups
    }


def load_task(session: Session, task_id: str, files: Attachments) -> Task | None:
    return load_tasks(session, [task_id], files).get(task_id)


def group_model(group: GroupRecord, files: Attachments) -> Task:
    tasks = [to_model(Task, task, files) for task in group.tasks]
    needs_agent = not any(task.open for task in group.tasks) or any(
        task.needs_agent and (task.status == "needs_info" or (group.as_answered and task.unread))
        for task in group.tasks
    )
    return to_model(
        Task, group, files, status=group_status(tasks), needs_agent=needs_agent, tasks=tasks
    )
