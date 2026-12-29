"""Admin system overview and configuration checks."""

from __future__ import annotations

import csv
import io
import os
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import get_db, require_role
from app.core.config import settings
from app.db.models.user import User
from app.models.agent import Agent, AgentResource
from app.models.file_transfer import FileTransfer
from app.models.health_check import HealthCheck
from app.models.lab import WaitlistEntry
from app.models.reservation import Reservation
from app.models.session import TargetSession
from app.models.target import Target
from app.models.target_capability import TargetCapability
from app.providers.registry import (
    AGENT_FAMILIES,
    CAPABILITY_PROVIDERS,
    SimulationDisabled,
    build_provider,
    provider_mode,
    simulation_allowed,
)
from app.repositories.agent_repository import AgentRepository
from app.services.agent_service import AgentService
from app.services.lab_settings import LabSettings

router = APIRouter(prefix="/system", tags=["System"])

DB = Annotated[Session, Depends(get_db)]
SECRET_ENV_KEYS = ("api_key_env", "bearer_token_env", "basic_username_env", "basic_password_env")


class Issue(BaseModel):
    severity: Literal["error", "warning"]
    message: str
    target_id: str | None = None
    target_name: str | None = None


class PowerCheckRequest(BaseModel):
    capability_type: Literal["power", "reset"] = "power"
    provider_config: dict[str, Any] = Field(default_factory=dict)


def _issue(severity: Literal["error", "warning"], message: str) -> dict[str, Any]:
    return Issue(severity=severity, message=message).model_dump()


def _apply_issue_filters(
    issues: list[dict[str, Any]],
    *,
    severity: Literal["error", "warning", "all"] = "all",
    offset: int = 0,
    limit: int = 100,
) -> list[dict[str, Any]]:
    selected = issues
    if severity != "all":
        selected = [item for item in selected if item.get("severity") == severity]
    start = max(offset, 0)
    end = start + max(limit, 0)
    return selected[start:end]


def _issue_counts(issues: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "total": len(issues),
        "errors": sum(1 for item in issues if item.get("severity") == "error"),
        "warnings": sum(1 for item in issues if item.get("severity") == "warning"),
    }


def _capability_issues(db: Session) -> list[Issue]:
    issues: list[Issue] = []
    agents = {agent.id: agent for agent in db.scalars(select(Agent)).all()}
    resources = set(db.scalars(select(AgentResource.id)).all())
    rows = db.execute(
        select(TargetCapability, Target.name, Target.status).join(Target, Target.id == TargetCapability.target_id)
    ).all()
    for capability, target_name, target_status in rows:
        if target_status == "retired":
            continue
        label = f"{target_name} · {capability.name}"

        def add(severity: Literal["error", "warning"], text: str) -> None:
            issues.append(Issue(severity=severity, message=f"{label}: {text}", target_id=capability.target_id,
                                target_name=target_name))

        if not capability.enabled:
            # Disabling an Agent disables its capabilities; re-enable them on the target once it is back.
            add("warning", "capability is disabled, so users cannot open sessions on it")
            continue

        family = CAPABILITY_PROVIDERS.get(capability.capability_type)
        agent_backed = bool(capability.agent_id and capability.resource_id)
        if agent_backed and family in AGENT_FAMILIES:
            agent = agents.get(capability.agent_id)
            if agent is None or capability.resource_id not in resources:
                add("error", "its Agent resource no longer exists; pick a new one")
            elif not agent.enabled:
                add("error", f"Agent '{agent.name}' is disabled")
            elif agent.status != "online":
                add("warning", f"Agent '{agent.name}' is offline")
            continue
        if capability.agent_id and not capability.resource_id:
            add("error", "Agent resource is missing; pick one again")
            continue
        config = capability.provider_config or {}
        try:
            mode = provider_mode(capability.capability_type, config, False)
        except ValueError as exc:
            add("error", str(exc))
            continue
        if mode == "simulated" and not simulation_allowed():
            add("error", "runs in simulated mode, which is disabled on this server")
        if mode == "unconfigured":
            add("error", "power capability has no driver configured")
        for key in SECRET_ENV_KEYS:
            name = config.get(key)
            if name and not os.environ.get(str(name)):
                add("error", f"environment variable {name} ({key}) is not set on the server")
    return issues


def _health_check_issues(db: Session) -> list[Issue]:
    issues: list[Issue] = []
    rows = db.execute(
        select(HealthCheck, Target.name, Target.status)
        .join(Target, Target.id == HealthCheck.target_id)
        .where(HealthCheck.enabled.is_(True), HealthCheck.consecutive_failures > 0)
    ).all()
    for check, name, status in rows:
        quarantined = check.maintenance_by_check and status == "maintenance"
        outcome = "board is in maintenance" if quarantined else f"{check.consecutive_failures} failure(s) so far"
        issues.append(
            Issue(
                severity="error" if quarantined else "warning",
                message=f"{name}: health check failed ({outcome}). {check.last_message or ''}".strip(),
                target_id=check.target_id,
                target_name=name,
            )
        )
    return issues


@router.get("/overview")
def overview(
    db: DB,
    severity: Literal["error", "warning", "all"] = "all",
    issues_limit: int = 50,
    _admin=Depends(require_role("admin")),
) -> dict[str, Any]:
    AgentService(AgentRepository(db)).mark_stale_offline()
    now = datetime.now(UTC)
    policy = LabSettings(db).policy()
    targets_by_status = dict(db.execute(select(Target.status, func.count()).group_by(Target.status)).all())
    agents = db.scalars(select(Agent)).all()

    def count(model, *conditions) -> int:
        return int(db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0)

    oldest_waiting_created_at = db.scalar(
        select(func.min(WaitlistEntry.created_at)).where(WaitlistEntry.status == "waiting")
    )
    oldest_waiting_minutes = None
    if oldest_waiting_created_at is not None:
        created_at = (
            oldest_waiting_created_at.replace(tzinfo=UTC)
            if oldest_waiting_created_at.tzinfo is None
            else oldest_waiting_created_at.astimezone(UTC)
        )
        oldest_waiting_minutes = round(max((now - created_at).total_seconds(), 0.0) / 60.0, 1)

    reservations_ending_soon = 0
    if policy.expiry_warning_minutes > 0:
        ending_soon_window = now + timedelta(minutes=policy.expiry_warning_minutes)
        reservations_ending_soon = count(
            Reservation,
            Reservation.status == "active",
            Reservation.starts_at <= now,
            Reservation.ends_at > now,
            Reservation.ends_at <= ending_soon_window,
        )

    payload = {
        "version": settings.app_version,
        "environment": settings.environment,
        "database": db.get_bind().dialect.name,
        "public_url": settings.targethub_public_url,
        "simulation_enabled": simulation_allowed(),
        "scheduler_enabled": settings.scheduler_enabled,
        "targets": {"total": sum(targets_by_status.values()), **targets_by_status},
        "reservations_active": count(Reservation, Reservation.status == "active"),
        "sessions_active": count(TargetSession, TargetSession.status == "active"),
        "reservations_ending_soon": reservations_ending_soon,
        "waitlist_waiting": count(WaitlistEntry, WaitlistEntry.status == "waiting"),
        "waitlist_processing": count(WaitlistEntry, WaitlistEntry.status == "processing"),
        "waitlist_fulfilled": count(WaitlistEntry, WaitlistEntry.status == "fulfilled"),
        "waitlist_cancelled": count(WaitlistEntry, WaitlistEntry.status == "cancelled"),
        "waitlist_expired": count(WaitlistEntry, WaitlistEntry.status == "expired"),
        "waitlist_oldest_waiting_minutes": oldest_waiting_minutes,
        "health_checks_enabled": count(HealthCheck, HealthCheck.enabled.is_(True)),
        "health_checks_failing": count(
            HealthCheck,
            HealthCheck.enabled.is_(True),
            HealthCheck.consecutive_failures > 0,
        ),
        "targets_maintenance_by_check": int(
            db.scalar(
                select(func.count())
                .select_from(HealthCheck)
                .join(Target, Target.id == HealthCheck.target_id)
                .where(
                    HealthCheck.enabled.is_(True),
                    HealthCheck.maintenance_by_check.is_(True),
                    Target.status == "maintenance",
                )
            )
            or 0
        ),
        "file_transfers_active": count(
            FileTransfer,
            FileTransfer.state.in_(("reserved", "receiving", "staged", "ready", "claimed")),
        ),
        "file_transfers_ready": count(FileTransfer, FileTransfer.state == "ready"),
        "users": {"total": count(User), "active": count(User, User.is_active.is_(True))},
        "agents": {
            "total": len(agents),
            "online": sum(1 for agent in agents if agent.enabled and agent.status == "online"),
            "disabled": sum(1 for agent in agents if not agent.enabled),
        },
        "issues": [],
    }

    issues = [issue.model_dump() for issue in [*_capability_issues(db), *_health_check_issues(db)]]
    oldest_waiting_minutes = payload["waitlist_oldest_waiting_minutes"]
    if oldest_waiting_minutes is not None and oldest_waiting_minutes >= policy.overview_waitlist_stale_minutes:
        issues.append(
            _issue(
                "warning",
                (
                    "Waitlist pressure is high: oldest waiting entry is "
                    f"{oldest_waiting_minutes:.1f} minutes old "
                    f"(threshold {policy.overview_waitlist_stale_minutes} minutes)"
                ),
            )
        )
    ending_soon = int(payload["reservations_ending_soon"])
    if ending_soon >= policy.overview_ending_soon_alert_count:
        issues.append(
            _issue(
                "warning",
                (
                    "Many reservations are ending soon: "
                    f"{ending_soon} active reservation(s) within the warning window "
                    f"(threshold {policy.overview_ending_soon_alert_count})"
                ),
            )
        )
    payload["issue_counts"] = _issue_counts(issues)
    payload["issues"] = _apply_issue_filters(issues, severity=severity, limit=issues_limit)
    return payload


@router.get("/overview.csv")
def overview_csv(
    db: DB,
    severity: Literal["error", "warning", "all"] = "all",
    _admin=Depends(require_role("admin")),
) -> Response:
    body = overview(db, severity=severity, issues_limit=100000, _admin=_admin)
    row = {
        "version": body["version"],
        "environment": body["environment"],
        "database": body["database"],
        "targets_total": body["targets"]["total"],
        "reservations_active": body["reservations_active"],
        "sessions_active": body["sessions_active"],
        "reservations_ending_soon": body["reservations_ending_soon"],
        "waitlist_waiting": body["waitlist_waiting"],
        "waitlist_processing": body["waitlist_processing"],
        "waitlist_oldest_waiting_minutes": body["waitlist_oldest_waiting_minutes"],
        "health_checks_enabled": body["health_checks_enabled"],
        "health_checks_failing": body["health_checks_failing"],
        "targets_maintenance_by_check": body["targets_maintenance_by_check"],
        "file_transfers_active": body["file_transfers_active"],
        "file_transfers_ready": body["file_transfers_ready"],
        "users_total": body["users"]["total"],
        "agents_total": body["agents"]["total"],
        "issues_count": len(body["issues"]),
    }
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(row.keys()))
    writer.writeheader()
    writer.writerow(row)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    return Response(
        buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="targethub-overview-{stamp}.csv"'},
    )


@router.get("/issues")
def issues(
    db: DB,
    severity: Literal["error", "warning", "all"] = "all",
    offset: int = 0,
    limit: int = 100,
    _admin=Depends(require_role("admin")),
) -> dict[str, Any]:
    body = overview(db, severity="all", issues_limit=100000, _admin=_admin)
    all_issues = body["issues"]
    filtered_total = len(_apply_issue_filters(all_issues, severity=severity, limit=100000))
    return {
        "items": _apply_issue_filters(all_issues, severity=severity, offset=offset, limit=limit),
        "total": filtered_total,
        "offset": offset,
        "limit": limit,
        "severity": severity,
        "counts": _issue_counts(all_issues),
    }


@router.post("/power-check")
def power_check(request: PowerCheckRequest, _admin=Depends(require_role("admin"))) -> dict[str, Any]:
    """Read-only status call against a server-hosted power configuration (no reservation needed)."""
    try:
        provider = build_provider(request.capability_type, "power-check", request.provider_config)
        result = provider.execute("status")
    except SimulationDisabled as exc:
        return {"success": False, "message": str(exc), "data": None}
    except ValueError as exc:
        return {"success": False, "message": f"Invalid configuration: {exc}", "data": None}
    except Exception as exc:  # noqa: BLE001 - report any driver failure to the admin
        return {"success": False, "message": f"Check failed: {exc}", "data": None}
    return {"success": result.success, "message": result.message, "data": result.data}
