from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    ColumnElement,
    Connection,
    Enum,
    String,
    Table,
    column,
    create_engine,
    event,
    inspect,
    literal,
    select,
    table,
    type_coerce,
)
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.schema import CreateTable

from human_mcp.store.records import Record, SessionRecord, TaskRecord

RENAMED_OUTCOMES: dict[tuple[object, object], dict[str, str]] = {
    ("failed", None): {"status": "declined", "decline_kind": "cannot"},
    ("declined", "too_much_effort"): {"decline_kind": "not_now"},
}
SQLITE_MASTER = table("sqlite_master", column("name", String), column("sql", String))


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


def open_database(path: Path, now: float) -> sessionmaker[Session]:
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False})
    event.listen(engine, "connect", use_wal_and_foreign_keys)
    sessions = sessionmaker(engine, expire_on_commit=False)
    with sessions.begin() as session:
        migrate(session, now)
    return sessions


def migrate(session: Session, now: float) -> None:
    connection = session.connection()
    stored = dict(session.execute(select(SQLITE_MASTER.c.name, SQLITE_MASTER.c.sql)).all())
    tables = Record.metadata.sorted_tables
    compiled = {table.name: str(CreateTable(table).compile(connection)).strip() for table in tables}
    if all(stored.get(name) == sql for name, sql in compiled.items()):
        return
    rows = {
        table.name: [
            upgraded(row._asdict())
            for row in session.execute(
                select(*(as_stored(table.c[name]) for name in columns(connection, table))).order_by(
                    column("rowid")
                )
            )
        ]
        for table in tables
        if table.name in stored
    }
    Record.metadata.drop_all(connection)
    Record.metadata.create_all(connection)
    for each in tables:
        if rows.get(each.name):
            session.execute(each.insert(), rows[each.name])
    owners = select(TaskRecord.session, literal(now)).where(
        TaskRecord.open, TaskRecord.session.is_not(None)
    )
    session.execute(
        insert(SessionRecord)
        .from_select([SessionRecord.id, SessionRecord.last_seen_at], owners.distinct())
        .on_conflict_do_nothing()
    )


def columns(connection: Connection, table: Table) -> list[str]:
    stored = {each["name"] for each in inspect(connection).get_columns(table.name)}
    return [each.name for each in table.c if each.name in stored]
