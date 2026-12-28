import base64
import hashlib
import hmac
import json
from datetime import UTC, datetime

from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.exceptions import ConflictResource, ResourceNotFound
from app.models.agent import Agent
from app.models.agent_config import AgentConfigApply
from app.repositories.agent_config_repository import AgentConfigRepository
from app.schemas.agent import (
    AgentConfigApplyReport,
    AgentConfigApplyStateResponse,
    AgentConfigEnvelope,
    AgentConfigStateResponse,
    AgentConfigUpdate,
    AgentConfigVersionResponse,
    AgentManagedConfig,
    SignedAgentConfigEnvelope,
)
from app.services.audit_service import AuditService


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def derive_config_signing_key(agent_id: str) -> str:
    message = f"targethub-agent-config-signing:v1:{agent_id}".encode()
    key_bytes = hmac.new(settings.secret_key.encode(), message, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(key_bytes).rstrip(b"=").decode()


def _decode_signing_key(agent_id: str) -> bytes:
    encoded = derive_config_signing_key(agent_id)
    return base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))


class AgentConfigService:
    def __init__(self, repository: AgentConfigRepository, audit: AuditService):
        self.repository = repository
        self.audit = audit

    @staticmethod
    def _digest(config: AgentManagedConfig) -> str:
        return hashlib.sha256(canonical_json(config.model_dump(mode="json"))).hexdigest()

    @staticmethod
    def _apply_state(
        item: AgentConfigApply | None, config_sha256: str
    ) -> AgentConfigApplyStateResponse | None:
        if item is None:
            return None
        return AgentConfigApplyStateResponse(
            version=item.reported_version,
            status=item.status,
            message=item.message,
            digest=config_sha256,
            attempts=item.attempts,
            reported_at=item.reported_at,
        )

    @staticmethod
    def _safe_message(value: str) -> str:
        return "".join(character if ord(character) >= 32 else " " for character in value)[:512]

    def _state_for(self, agent: Agent) -> AgentConfigStateResponse:
        latest = self.repository.latest_version(agent.id)
        if latest is None:
            return AgentConfigStateResponse(
                agent_id=agent.id,
                desired_version=0,
                config=None,
                config_sha256=None,
                apply=None,
                profiles=agent.profile_catalog or [],
            )
        return AgentConfigStateResponse(
            agent_id=agent.id,
            desired_version=latest.version,
            config=AgentManagedConfig.model_validate(latest.desired_config),
            config_sha256=latest.config_sha256,
            apply=self._apply_state(latest.apply, latest.config_sha256),
            profiles=agent.profile_catalog or [],
        )

    def state(self, agent_id: str) -> AgentConfigStateResponse:
        agent = self.repository.get_agent_locked(agent_id)
        if agent is None:
            raise ResourceNotFound("Agent", agent_id)
        return self._state_for(agent)

    def history(self, agent_id: str, limit: int) -> list[AgentConfigVersionResponse]:
        agent = self.repository.get_agent_locked(agent_id)
        if agent is None:
            raise ResourceNotFound("Agent", agent_id)
        return [
            AgentConfigVersionResponse.model_validate(item)
            for item in self.repository.history(agent_id, limit)
        ]

    def publish(
        self, agent_id: str, update: AgentConfigUpdate, actor_id: str
    ) -> AgentConfigStateResponse:
        db = self.repository.db
        try:
            agent = self.repository.get_agent_locked(agent_id)
            if agent is None:
                raise ResourceNotFound("Agent", agent_id)
            latest = self.repository.latest_version(agent_id)
            current_version = latest.version if latest else 0
            if update.expected_version != current_version:
                raise ConflictResource(
                    f"Agent config version is {current_version}; reload before publishing"
                )
            payload = update.config.model_dump(mode="json")
            digest = self._digest(update.config)
            version = self.repository.stage_version(
                agent, current_version + 1, payload, digest, actor_id
            )
            self.audit.stage_required(
                "agent.config.publish",
                user_id=actor_id,
                target_id=agent.id,
                detail=json.dumps(
                    {
                        "agent_id": agent.id,
                        "version": version.version,
                        "digest_prefix": digest[:12],
                    },
                    sort_keys=True,
                ),
            )
            db.commit()
            db.refresh(agent)
            return self._state_for(agent)
        except IntegrityError as exc:
            db.rollback()
            raise ConflictResource("Agent config changed concurrently; reload and retry") from exc
        except Exception:
            db.rollback()
            raise

    def signing_key(self, agent: Agent, source: str) -> str:
        if source not in {"enrollment", "legacy"}:
            raise ValueError("invalid signing-key source")
        try:
            self.audit.stage_required(
                "agent.config.signing_key.issue",
                target_id=agent.id,
                detail=json.dumps(
                    {"agent_id": agent.id, "source": source}, sort_keys=True
                ),
            )
            self.repository.db.commit()
        except Exception:
            self.repository.db.rollback()
            raise
        return derive_config_signing_key(agent.id)

    def pull(
        self, agent: Agent, applied_version: int
    ) -> SignedAgentConfigEnvelope | None:
        latest = self.repository.latest_version(agent.id)
        if latest is None or latest.version <= applied_version:
            return None
        config = AgentManagedConfig.model_validate(latest.desired_config)
        envelope = AgentConfigEnvelope(
            agent_id=agent.id,
            version=latest.version,
            schema_version=latest.schema_version,
            config=config,
            config_sha256=latest.config_sha256,
            issued_at=datetime.now(UTC),
        )
        signed = envelope.model_dump(mode="json")
        signature = hmac.new(
            _decode_signing_key(agent.id), canonical_json(signed), hashlib.sha256
        ).hexdigest()
        return SignedAgentConfigEnvelope(
            envelope=envelope, signature=f"hmac-sha256:{signature}"
        )

    def report_apply(
        self, agent: Agent, report: AgentConfigApplyReport
    ) -> AgentConfigApplyStateResponse:
        db = self.repository.db
        try:
            found = self.repository.get_version(agent.id, report.version)
            if found is None:
                raise ResourceNotFound("Agent config version", str(report.version))
            version, apply = found
            if report.digest != version.config_sha256:
                raise ConflictResource("Config digest does not match the requested version")
            if apply is None:
                apply = AgentConfigApply(
                    agent_id=agent.id,
                    config_version_id=version.id,
                    reported_version=version.version,
                    status="pending",
                )
                db.add(apply)
                db.flush()
            message = self._safe_message(report.message)
            if apply.status == report.status:
                state = self._apply_state(apply, version.config_sha256)
                assert state is not None
                return state
            apply.reported_version = version.version
            apply.status = report.status
            apply.message = message
            apply.attempts += 1
            apply.reported_at = datetime.now(UTC)
            self.audit.stage_required(
                "agent.config.apply",
                target_id=agent.id,
                detail=json.dumps(
                    {
                        "agent_id": agent.id,
                        "version": version.version,
                        "status": report.status,
                        "digest_prefix": report.digest[:12],
                    },
                    sort_keys=True,
                ),
            )
            db.commit()
            db.refresh(apply)
            state = self._apply_state(apply, version.config_sha256)
            assert state is not None
            return state
        except Exception:
            db.rollback()
            raise
