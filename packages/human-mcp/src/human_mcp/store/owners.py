from sqlalchemy import ColumnElement, exists, or_, select, true
from sqlalchemy.orm import Session, aliased

from human_mcp.models import TaskRequest
from human_mcp.store.records import TaskRecord, task_or_member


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
