from collections.abc import Callable

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session, sessionmaker

from human_mcp.models import Capability, capability_id
from human_mcp.store.records import CapabilityRecord


class CapabilityStore:
    human: str
    _clock: Callable[[], float]
    _sessions: sessionmaker[Session]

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
