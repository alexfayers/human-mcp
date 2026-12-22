from sqlalchemy import ColumnElement, Select, exists, func, or_, select, true
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, aliased

from human_mcp.models import TaskRequest
from human_mcp.store.records import SessionRecord, TaskRecord, task_or_member

ORPHANED_SECONDS = 5 * 60
ABANDONED_SECONDS = 60 * 60


class NoTask(LookupError):
    pass


def owned_by(task_id: str, owner: str | None) -> ColumnElement[bool]:
    if not owner:
        return true()
    other = aliased(TaskRecord)
    return ~exists().where(
        or_(other.id == task_id, other.group_id == task_id),
        other.session.is_not(None),
        other.session != owner,
    )


def owns(session: Session, task_id: str, owner: str | None) -> bool:
    query = select(exists().where(task_or_member(task_id)) & owned_by(task_id, owner))
    return bool(session.scalar(query))


def follows(session: Session, request: TaskRequest) -> None:
    if request.after and not owns(session, request.after, request.session):
        raise NoTask(request.after)


def touch(db: Session, session: str, now: float) -> None:
    upsert = insert(SessionRecord).values(id=session, last_seen_at=now)
    db.execute(
        upsert.on_conflict_do_update(
            index_elements=[SessionRecord.id],
            set_={"last_seen_at": upsert.excluded.last_seen_at},
        )
    )


def orphans(human: str, cwd: str | None, session: str, now: float) -> Select[str]:
    cutoff = now - ABANDONED_SECONDS
    gone = select(SessionRecord.id).where(SessionRecord.last_seen_at < cutoff)
    waited = select(TaskRecord.session).where(
        TaskRecord.open, TaskRecord.session.is_not(None), TaskRecord.last_waited_at >= cutoff
    )
    unbound = TaskRecord.session.is_(None) & (
        func.coalesce(TaskRecord.last_waited_at, TaskRecord.created_at) < now - ORPHANED_SECONDS
    )
    return select(func.coalesce(TaskRecord.group_id, TaskRecord.id)).where(
        TaskRecord.human == human,
        TaskRecord.cwd == cwd,
        TaskRecord.open,
        TaskRecord.session.is_distinct_from(session),
        unbound | (TaskRecord.session.in_(gone) & TaskRecord.session.not_in(waited)),
    )
