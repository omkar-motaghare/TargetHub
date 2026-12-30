"""Waitlist for a specific busy target; auto-reserve when it becomes free."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.exceptions import ConflictResource, ResourceNotFound
from app.core.logging import logger
from app.models.lab import WaitlistEntry
from app.repositories.reservation_repository import ReservationRepository
from app.repositories.session_repository import SessionRepository
from app.repositories.target_repository import TargetRepository
from app.services.lab_settings import LabSettings
from app.services.notifier import Notifier
from app.services.reservation_service import ReservationService
from app.services.team_service import ensure_can_use


def _as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


class WaitlistService:
    def __init__(self, db: Session):
        self.db = db
        self.targets = TargetRepository(db)
        self.policy = LabSettings(db).policy()
        self.notifier = Notifier(db)

    def _reservations(self) -> ReservationService:
        return ReservationService(
            ReservationRepository(self.db),
            self.targets,
            SessionRepository(self.db),
            policy=self.policy,
            notifier=self.notifier,
        )

    def join(
        self,
        user_id: str,
        *,
        target_id: str,
        duration_minutes: int,
        note: str | None = None,
        privileged: bool = False,
    ) -> WaitlistEntry:
        if not target_id:
            raise ConflictResource("target_id is required")
        if duration_minutes > self.policy.max_duration_minutes:
            raise ConflictResource(
                f"Reservations are limited to {self.policy.max_duration_minutes} minutes by lab policy"
            )
        target = self.targets.get(target_id)
        if target is None:
            raise ResourceNotFound("Target", target_id)
        if not target.enabled or target.status == "retired":
            raise ConflictResource("Target is not reservable")
        if not privileged:
            ensure_can_use(self.db, target, user_id)
        duplicate = self.db.scalar(
            select(WaitlistEntry).where(
                WaitlistEntry.user_id == user_id,
                WaitlistEntry.status == "waiting",
                WaitlistEntry.target_id == target_id,
            )
        )
        if duplicate is not None:
            raise ConflictResource("You are already on this waitlist")
        entry = WaitlistEntry(
            user_id=user_id,
            target_id=target_id,
            tag=None,
            duration_minutes=duration_minutes,
            note=note,
            status="waiting",
            expires_at=datetime.now(UTC) + timedelta(hours=self.policy.waitlist_entry_ttl_hours),
        )
        self.db.add(entry)
        self.db.commit()
        self.db.refresh(entry)
        return entry

    def leave(self, user_id: str, entry_id: str, privileged: bool = False) -> WaitlistEntry:
        entry = self.db.get(WaitlistEntry, entry_id)
        if entry is None or (entry.user_id != user_id and not privileged):
            raise ResourceNotFound("Waitlist entry", entry_id)
        if entry.status != "waiting":
            raise ConflictResource(f"Waitlist entry is already {entry.status}")
        entry.status = "cancelled"
        self.db.commit()
        return entry

    def list(self, user_id: str | None = None, target_id: str | None = None, active_only: bool = True):
        statement = select(WaitlistEntry).order_by(WaitlistEntry.created_at.asc())
        if user_id:
            statement = statement.where(WaitlistEntry.user_id == user_id)
        if target_id:
            statement = statement.where(WaitlistEntry.target_id == target_id)
        if active_only:
            statement = statement.where(WaitlistEntry.status == "waiting")
        return list(self.db.scalars(statement).all())

    def position(self, entry: WaitlistEntry) -> int:
        """1-based place in its target queue; 0 when not waiting."""
        if entry.status != "waiting":
            return 0
        if not entry.target_id:
            return 0
        same_queue = WaitlistEntry.target_id == entry.target_id
        ahead = self.db.scalars(
            select(WaitlistEntry.id).where(
                same_queue, WaitlistEntry.status == "waiting", WaitlistEntry.created_at <= entry.created_at
            )
        ).all()
        return len(ahead)

    def _claim(self, entry_id: str, from_status: str, to_status: str) -> bool:
        changed = self.db.execute(
            update(WaitlistEntry)
            .where(WaitlistEntry.id == entry_id, WaitlistEntry.status == from_status)
            .values(status=to_status)
        ).rowcount
        self.db.commit()
        return changed == 1

    def _recent_fulfilled_counts(self, now: datetime) -> dict[str, int]:
        horizon = now - timedelta(hours=self.policy.waitlist_entry_ttl_hours)
        rows = self.db.scalars(
            select(WaitlistEntry).where(
                WaitlistEntry.status == "fulfilled",
                WaitlistEntry.fulfilled_at >= horizon,
            )
        ).all()
        counts: dict[str, int] = {}
        for row in rows:
            counts[row.user_id] = counts.get(row.user_id, 0) + 1
        return counts

    @staticmethod
    def _entry_priority(entry: WaitlistEntry, recent_fulfilled_count: int) -> datetime:
        """Fair queue ordering with bounded anti-starvation penalty.

        We keep FIFO as the base order, but users with many recent fulfilled
        waitlist entries get a small delay so one person cannot repeatedly win a
        busy queue. The delay is capped, so older entries still rise naturally.
        """

        base = _as_utc(entry.created_at) or datetime.min.replace(tzinfo=UTC)
        penalty_steps = min(max(recent_fulfilled_count, 0), 4)
        return base + timedelta(minutes=10 * penalty_steps)

    def process(self, now: datetime | None = None) -> int:
        """Fulfil waiting entries in FIFO order; returns how many got a reservation."""
        now = now or datetime.now(UTC)
        fulfilled = 0
        recent_fulfilled = self._recent_fulfilled_counts(now)
        entries = list(
            self.db.scalars(
                select(WaitlistEntry).where(WaitlistEntry.status == "waiting")
            ).all()
        )
        entries.sort(key=lambda entry: self._entry_priority(entry, recent_fulfilled.get(entry.user_id, 0)))
        for entry in entries:
            if _as_utc(entry.expires_at) and _as_utc(entry.expires_at) <= now:
                if self._claim(entry.id, "waiting", "expired"):
                    self.notifier.event(
                        "waitlist.expired",
                        "Your waitlist entry expired before a target became free",
                        user_id=entry.user_id,
                        target_id=entry.target_id,
                    )
                continue
            if not self._claim(entry.id, "waiting", "processing"):
                continue
            reservation = None
            try:
                service = self._reservations()
                if entry.target_id:
                    reservation = service.create_reservation(
                        entry.target_id,
                        entry.user_id,
                        now,
                        now + timedelta(minutes=entry.duration_minutes),
                        note=entry.note or "via waitlist",
                    )
                else:
                    reservation = None
            except (ConflictResource, ResourceNotFound):
                reservation = None
            except Exception as exc:  # pragma: no cover - keep the queue moving
                logger.warning(f"waitlist entry {entry.id} failed: {exc}")
                reservation = None
            if reservation is None:
                self._claim(entry.id, "processing", "waiting")
                continue
            entry = self.db.get(WaitlistEntry, entry.id)
            entry.status = "fulfilled"
            entry.reservation_id = reservation.id
            entry.fulfilled_at = now
            self.db.commit()
            recent_fulfilled[entry.user_id] = recent_fulfilled.get(entry.user_id, 0) + 1
            fulfilled += 1
            target = self.targets.get(reservation.target_id)
            name = target.name if target else reservation.target_id
            self.notifier.event(
                "waitlist.fulfilled",
                f"[{name}] is now reserved for {entry.user_id} until {_as_utc(reservation.ends_at):%H:%M} UTC",
                user_id=entry.user_id,
                target_id=reservation.target_id,
                reservation_id=reservation.id,
                data={"target": name, "user_id": entry.user_id, "reservation_id": reservation.id},
            )
        return fulfilled

    def calendar_overview(self, *, user_id: str, include_all_users: bool = False) -> list[dict]:
        now = datetime.now(UTC)
        waiting = list(
            self.db.scalars(
                select(WaitlistEntry)
                .where(WaitlistEntry.status == "waiting")
                .order_by(WaitlistEntry.target_id.asc(), WaitlistEntry.created_at.asc())
            ).all()
        )
        if not waiting:
            return []

        target_ids = sorted({entry.target_id for entry in waiting if entry.target_id})
        visible: dict[str, object] = {}
        for target_id in target_ids:
            target = self.targets.get(target_id)
            if target is None:
                continue
            if include_all_users or self._can_view_target(target, user_id):
                visible[target_id] = target
        if not visible:
            return []

        reservations = ReservationRepository(self.db).active_by_target()
        grouped: dict[str, list[WaitlistEntry]] = {}
        for entry in waiting:
            if entry.target_id in visible:
                grouped.setdefault(entry.target_id, []).append(entry)

        rows: list[dict] = []
        for target_id in sorted(grouped):
            target = visible[target_id]
            queue = grouped[target_id]
            active = sorted(
                reservations.get(target_id, []),
                key=lambda reservation: _as_utc(reservation.starts_at) or now,
            )
            current = next(
                (
                    reservation
                    for reservation in active
                    if (_as_utc(reservation.starts_at) or now) <= now < (_as_utc(reservation.ends_at) or now)
                ),
                None,
            )
            estimate, note = self._estimate_availability(now=now, target=target, current=current)
            rows.append(
                {
                    "target_id": target_id,
                    "target_name": target.name,
                    "target_status": target.status,
                    "current_owner": current.user_id if current is not None else None,
                    "current_reservation_ends_at": _as_utc(current.ends_at) if current is not None else None,
                    "estimated_available_at": estimate,
                    "estimate_note": note,
                    "queue": [
                        {
                            "id": entry.id,
                            "user_id": entry.user_id,
                            "position": index,
                            "duration_minutes": entry.duration_minutes,
                            "status": entry.status,
                            "queued_at": _as_utc(entry.created_at),
                        }
                        for index, entry in enumerate(queue, start=1)
                    ],
                }
            )
        return rows

    def _estimate_availability(self, *, now: datetime, target, current) -> tuple[datetime | None, str]:
        if not target.enabled or target.status in {"maintenance", "retired"}:
            return None, "pending: target is not currently reservable"
        if current is None:
            if self.policy.target_cooldown_minutes > 0:
                last_end = ReservationRepository(self.db).last_used_at(target.id)
                if last_end is not None:
                    available = _as_utc(last_end) + timedelta(minutes=self.policy.target_cooldown_minutes)
                    if available is not None and available > now:
                        return available, "approximate: includes cooldown from last reservation"
                return now, "approximate: next scheduler cycle after cooldown checks"
            return now, "approximate: available now or on next scheduler cycle"
        ends_at = _as_utc(current.ends_at)
        if ends_at is None:
            return None, "pending: reservation timing unavailable"
        estimate = ends_at
        if self.policy.target_cooldown_minutes > 0:
            estimate = ends_at + timedelta(minutes=self.policy.target_cooldown_minutes)
            return estimate, "approximate: includes current reservation end + cooldown"
        return estimate, "approximate: based on current reservation end"

    def _can_view_target(self, target, user_id: str) -> bool:
        return user_id == "" or self._team_allowed(target.id, user_id)

    def _team_allowed(self, target_id: str, user_id: str) -> bool:
        from app.services.team_service import can_use_target

        return can_use_target(self.db, target_id, user_id)
