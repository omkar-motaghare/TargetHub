from __future__ import annotations

from copy import deepcopy
from datetime import datetime

from sqlalchemy import and_, or_, select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import set_committed_value

from app.models.agent_operation import AgentOperation
from app.models.session import TargetSession


class AgentOperationRepository:
    def __init__(self, db: Session):
        self.db = db

    def create(self, entry: AgentOperation, *, commit: bool = True) -> AgentOperation:
        self.db.add(entry)
        if commit:
            self.db.commit()
            self.db.refresh(entry)
        else:
            self.db.flush(objects=[entry])
        return entry

    def get(self, operation_id: str) -> AgentOperation | None:
        statement = (
            select(AgentOperation)
            .where(AgentOperation.id == operation_id)
            .execution_options(populate_existing=True)
        )
        return self.db.scalars(statement).first()

    def snapshot(self, operation_id: str) -> AgentOperation | None:
        """Fresh read that ends its transaction (pollers must not hold one open)."""
        operation = self.get(operation_id)
        if operation is not None:
            self.db.expunge(operation)
        self.db.commit()
        return operation

    def save(self, entry: AgentOperation) -> AgentOperation:
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def clear_terminal_payload(self, operation_id: str) -> None:
        self.db.execute(
            update(AgentOperation)
            .where(AgentOperation.id == operation_id)
            .values(params={}, result_data={})
        )
        self.db.commit()

    def claim_next(
        self,
        *,
        agent_id: str,
        now: datetime,
        lease_expires_at: datetime,
        allowed_operations: list[str],
    ) -> AgentOperation | None:
        statement = (
            select(AgentOperation)
            .where(
                AgentOperation.agent_id == agent_id,
                AgentOperation.operation.in_(allowed_operations),
                or_(
                    AgentOperation.status == "pending",
                    and_(
                        AgentOperation.status == "in_progress",
                        AgentOperation.lease_expires_at.is_not(None),
                        AgentOperation.lease_expires_at <= now,
                    ),
                ),
            )
            .order_by(AgentOperation.requested_at.asc())
        )
        candidates = list(self.db.scalars(statement.limit(5)).all())
        for operation in candidates:
            claim_guard = self._claim_guard(operation)
            dispatch_params = deepcopy(operation.params or {})
            consume_auth = (
                operation.operation == "open"
                and "auth" in dispatch_params
                and (
                    (
                        dispatch_params.get("protocol") == "ssh"
                        and not dispatch_params.get("resume")
                    )
                    or dispatch_params.get("transport") == "file"
                )
            )
            persisted_params = (
                {key: value for key, value in dispatch_params.items() if key != "auth"}
                if consume_auth
                else dispatch_params
            )
            # Claiming and consuming one-time auth must be atomic across Hub workers.
            claimed = self.db.execute(
                update(AgentOperation)
                .where(claim_guard)
                .values(
                    status="in_progress",
                    dispatched_at=now,
                    lease_expires_at=lease_expires_at,
                    params=persisted_params,
                )
                .execution_options(synchronize_session=False)
            ).rowcount
            self.db.commit()
            if claimed == 1:
                dispatch = self.get(operation.id)
                if dispatch is not None and consume_auth:
                    set_committed_value(dispatch, "params", dispatch_params)
                    setattr(dispatch, "_one_time_auth_consumed", True)
                return dispatch
        return None

    @staticmethod
    def _claim_guard(operation: AgentOperation):
        guard = and_(
            AgentOperation.id == operation.id,
            AgentOperation.status == operation.status,
        )
        if operation.status == "in_progress":
            guard = and_(
                guard,
                AgentOperation.lease_expires_at == operation.lease_expires_at,
            )
        return guard

    def expire_stale(self, *, agent_id: str, now: datetime, pending_before: datetime) -> int:
        """Time out operations whose lease lapsed or that nobody claimed in time."""
        result = self.db.execute(
            update(AgentOperation)
            .where(
                AgentOperation.agent_id == agent_id,
                or_(
                    and_(
                        AgentOperation.status == "in_progress",
                        AgentOperation.lease_expires_at.is_not(None),
                        AgentOperation.lease_expires_at <= now,
                    ),
                    and_(
                        AgentOperation.status == "pending",
                        AgentOperation.requested_at <= pending_before,
                    ),
                ),
            )
            .values(
                status="timed_out",
                detail="Operation expired before the Agent completed it",
                completed_at=now,
                lease_expires_at=None,
            )
        )
        terminal_sessions = select(TargetSession.id).where(
            TargetSession.capability_type.in_(("ssh", "telnet", "ftp", "sftp"))
        )
        self.db.execute(
            update(AgentOperation)
            .where(
                AgentOperation.agent_id == agent_id,
                AgentOperation.session_id.in_(terminal_sessions),
                AgentOperation.status == "timed_out",
            )
            .values(params={}, result_data={})
        )
        self.db.commit()
        return result.rowcount
