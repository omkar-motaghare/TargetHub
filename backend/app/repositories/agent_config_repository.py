from sqlalchemy.orm import Session

from app.models.agent import Agent
from app.models.agent_config import AgentConfigApply, AgentConfigVersion


class AgentConfigRepository:
    def __init__(self, db: Session):
        self.db = db

    def get_agent_locked(self, agent_id: str) -> Agent | None:
        return (
            self.db.query(Agent)
            .filter(Agent.id == agent_id)
            .with_for_update()
            .first()
        )

    def latest_version(self, agent_id: str) -> AgentConfigVersion | None:
        return (
            self.db.query(AgentConfigVersion)
            .filter(AgentConfigVersion.agent_id == agent_id)
            .order_by(AgentConfigVersion.version.desc())
            .first()
        )

    def get_version(
        self, agent_id: str, version: int
    ) -> tuple[AgentConfigVersion, AgentConfigApply | None] | None:
        row = (
            self.db.query(AgentConfigVersion)
            .filter(
                AgentConfigVersion.agent_id == agent_id,
                AgentConfigVersion.version == version,
            )
            .with_for_update()
            .first()
        )
        if row is None:
            return None
        return row, row.apply

    def history(self, agent_id: str, limit: int) -> list[AgentConfigVersion]:
        return (
            self.db.query(AgentConfigVersion)
            .filter(AgentConfigVersion.agent_id == agent_id)
            .order_by(AgentConfigVersion.version.desc())
            .limit(limit)
            .all()
        )

    def stage_version(
        self,
        agent: Agent,
        version: int,
        desired_config: dict,
        config_sha256: str,
        created_by: str,
    ) -> AgentConfigVersion:
        item = AgentConfigVersion(
            agent_id=agent.id,
            version=version,
            schema_version=1,
            desired_config=desired_config,
            config_sha256=config_sha256,
            created_by=created_by,
        )
        self.db.add(item)
        self.db.flush()
        apply = AgentConfigApply(
            agent_id=agent.id,
            config_version_id=item.id,
            reported_version=version,
            status="pending",
        )
        self.db.add(apply)
        item.apply = apply
        return item


