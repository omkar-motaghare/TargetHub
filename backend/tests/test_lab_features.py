"""Reservation policy, extend, calendar, maintenance, waitlist, notifications, webhooks."""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from app.models.lab import WaitlistEntry
from app.models.reservation import Reservation
from app.services.scheduler import run_maintenance
from tests.helpers import api_client, auth, bootstrap, create_user, enroll_agent, heartbeat, reserve


def _target(client, admin, name):
    response = client.post("/api/v1/targets", json={"name": name}, headers=auth(admin))
    assert response.status_code == 201, response.text
    return response.json()


def _window(start_offset_min=0, minutes=30):
    start = datetime.now(UTC) + timedelta(minutes=start_offset_min)
    return start.isoformat(), (start + timedelta(minutes=minutes)).isoformat()


def _reserve_raw(client, token, target_id, start_offset_min=0, minutes=30):
    starts, ends = _window(start_offset_min, minutes)
    return client.post(
        "/api/v1/reservations",
        json={"target_id": target_id, "starts_at": starts, "ends_at": ends},
        headers=auth(token),
    )


def test_policy_limits_duration_advance_and_quota_but_not_admins(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice = create_user(client, admin, "alice")
        policy = client.get("/api/v1/settings/policy", headers=auth(alice)).json()
        policy.update(max_duration_minutes=60, max_advance_days=1, max_active_reservations_per_user=1)
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(alice)).status_code == 403
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(admin)).status_code == 200

        b1, b2 = _target(client, admin, "B1"), _target(client, admin, "B2")
        too_long = _reserve_raw(client, alice, b1["id"], minutes=120)
        assert too_long.status_code == 409 and "60 minutes" in too_long.json()["detail"]
        too_far = _reserve_raw(client, alice, b1["id"], start_offset_min=3 * 24 * 60)
        assert too_far.status_code == 409 and "ahead" in too_far.json()["detail"]
        past = _reserve_raw(client, alice, b1["id"], start_offset_min=-60, minutes=90)
        assert past.status_code == 409 and "past" in past.json()["detail"]
        assert _reserve_raw(client, alice, b1["id"]).status_code == 201
        quota = _reserve_raw(client, alice, b2["id"])
        assert quota.status_code == 409 and "at most 1" in quota.json()["detail"]
        assert _reserve_raw(client, admin, b2["id"], minutes=600).status_code == 201


def test_policy_enforces_weekday_blocks_and_target_cooldown(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice = create_user(client, admin, "alice")
        policy = client.get("/api/v1/settings/policy", headers=auth(admin)).json()
        policy.update(target_cooldown_minutes=30, blocked_weekdays=[0])
        assert client.put("/api/v1/settings/policy", json=policy, headers=auth(admin)).status_code == 200

        board = _target(client, admin, "B1")
        base = reserve(client, admin, board["id"], minutes=30)

        cooldown_start = datetime.fromisoformat(base["ends_at"]).astimezone(UTC) + timedelta(minutes=5)
        cooldown_end = cooldown_start + timedelta(minutes=30)
        blocked = client.post(
            "/api/v1/reservations",
            json={
                "target_id": board["id"],
                "starts_at": cooldown_start.isoformat(),
                "ends_at": cooldown_end.isoformat(),
            },
            headers=auth(alice),
        )
        assert blocked.status_code == 409 and "cooldown" in blocked.json()["detail"]

        now = datetime.now(UTC)
        next_monday_days = (7 - now.weekday()) % 7
        if next_monday_days == 0:
            next_monday_days = 7
        monday_start = (now + timedelta(days=next_monday_days)).replace(hour=10, minute=0, second=0, microsecond=0)
        monday_end = monday_start + timedelta(minutes=30)
        monday = client.post(
            "/api/v1/reservations",
            json={
                "target_id": board["id"],
                "starts_at": monday_start.isoformat(),
                "ends_at": monday_end.isoformat(),
            },
            headers=auth(alice),
        )
        assert monday.status_code == 409 and "weekday" in monday.json()["detail"]


def test_extend_updates_reservation_and_sessions_and_respects_next_booking(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "B1")
        mine = reserve(client, alice, board["id"], minutes=30)
        extended = client.post(f"/api/v1/reservations/{mine['id']}/extend", json={"extend_minutes": 15}, headers=auth(alice))
        assert extended.status_code == 200
        assert datetime.fromisoformat(extended.json()["ends_at"]) > datetime.fromisoformat(mine["ends_at"])

        assert _reserve_raw(client, bob, board["id"], start_offset_min=50, minutes=30).status_code == 201
        blocked = client.post(f"/api/v1/reservations/{mine['id']}/extend", json={"extend_minutes": 30}, headers=auth(alice))
        assert blocked.status_code == 409 and "bob" in blocked.json()["detail"]
        not_owner = client.post(f"/api/v1/reservations/{mine['id']}/extend", json={"extend_minutes": 1}, headers=auth(bob))
        assert not_owner.status_code == 409


def test_availability_and_calendar_are_visible_to_everyone(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "B1")
        reserve(client, alice, board["id"])
        listed = client.get("/api/v1/targets", headers=auth(bob)).json()
        assert listed[0]["availability"]["state"] == "reserved"
        assert listed[0]["availability"]["reserved_by"] == "alice"
        # Bob's own list is private, but the calendar shows everyone's bookings.
        assert client.get("/api/v1/reservations", headers=auth(bob)).json() == []
        calendar = client.get("/api/v1/reservations/calendar", headers=auth(bob)).json()
        assert [item["user_id"] for item in calendar] == ["alice"]


def test_maintenance_blocks_reservations_and_is_announced(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice = create_user(client, admin, "alice")
        board = _target(client, admin, "B1")
        updated = client.put(
            f"/api/v1/targets/{board['id']}",
            json={"status": "maintenance", "status_reason": "USB hub broken"},
            headers=auth(admin),
        )
        assert updated.status_code == 200
        blocked = _reserve_raw(client, alice, board["id"])
        assert blocked.status_code == 409 and "USB hub broken" in blocked.json()["detail"]
        state = client.get(f"/api/v1/targets/{board['id']}", headers=auth(alice)).json()["availability"]
        assert state == {**state, "state": "maintenance", "reason": "USB hub broken"}
        back = client.put(f"/api/v1/targets/{board['id']}", json={"status": "available"}, headers=auth(admin)).json()
        assert back["status_reason"] is None
        bad = client.put(f"/api/v1/targets/{board['id']}", json={"status": "broken"}, headers=auth(admin))
        assert bad.status_code == 422


def test_waitlist_auto_reserves_when_target_is_released(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "B1")
        held = reserve(client, alice, board["id"])
        joined = client.post("/api/v1/waitlist", json={"target_id": board["id"], "duration_minutes": 45}, headers=auth(bob))
        assert joined.status_code == 201 and joined.json()["status"] == "waiting" and joined.json()["position"] == 1
        duplicate = client.post("/api/v1/waitlist", json={"target_id": board["id"]}, headers=auth(bob))
        assert duplicate.status_code == 409

        client.post(f"/api/v1/reservations/{held['id']}/release", headers=auth(alice))
        mine = client.get("/api/v1/reservations", headers=auth(bob)).json()
        assert len(mine) == 1 and mine[0]["target_id"] == board["id"] and mine[0]["status"] == "active"
        entry = client.get("/api/v1/waitlist", headers=auth(bob)).json()
        assert entry == []  # no longer waiting
        inbox = client.get("/api/v1/notifications", headers=auth(bob)).json()
        assert inbox and inbox[0]["kind"] == "waitlist.fulfilled"
        assert client.post("/api/v1/notifications/read", headers=auth(bob)).json() == {"updated": 1}
        assert client.get("/api/v1/notifications?unread=true", headers=auth(bob)).json() == []


def test_waitlist_can_be_left_and_rejoined(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "N1")
        held = reserve(client, alice, board["id"])
        entry = client.post(
            "/api/v1/waitlist",
            json={"target_id": board["id"], "duration_minutes": 30},
            headers=auth(bob),
        ).json()
        assert client.delete(f"/api/v1/waitlist/{entry['id']}", headers=auth(alice)).status_code == 404
        assert client.delete(f"/api/v1/waitlist/{entry['id']}", headers=auth(bob)).json()["status"] == "cancelled"
        again = client.post(
            "/api/v1/waitlist",
            json={"target_id": board["id"], "duration_minutes": 30},
            headers=auth(bob),
        ).json()
        assert again["status"] == "waiting"
        client.post(f"/api/v1/reservations/{held['id']}/release", headers=auth(alice))
        assert client.get("/api/v1/reservations", headers=auth(bob)).json()[0]["target_id"] == board["id"]


def test_waitlist_prioritises_users_with_fewer_recent_fulfilments(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "B1")
        held = reserve(client, admin, board["id"], minutes=20)

        now = datetime.now(UTC)
        with session_local() as db:
            db.add_all(
                [
                    WaitlistEntry(
                        user_id="alice",
                        target_id=board["id"],
                        duration_minutes=30,
                        status="fulfilled",
                        created_at=now - timedelta(hours=2),
                        fulfilled_at=now - timedelta(hours=1, minutes=30),
                    ),
                    WaitlistEntry(
                        user_id="alice",
                        target_id=board["id"],
                        duration_minutes=30,
                        status="fulfilled",
                        created_at=now - timedelta(hours=1, minutes=50),
                        fulfilled_at=now - timedelta(hours=1, minutes=20),
                    ),
                ]
            )
            db.commit()

        first = client.post("/api/v1/waitlist", json={"target_id": board["id"], "duration_minutes": 30}, headers=auth(alice))
        second = client.post("/api/v1/waitlist", json={"target_id": board["id"], "duration_minutes": 30}, headers=auth(bob))
        assert first.status_code == 201 and second.status_code == 201

        client.post(f"/api/v1/reservations/{held['id']}/release", headers=auth(admin))

        bob_reservations = client.get("/api/v1/reservations", headers=auth(bob)).json()
        alice_reservations = client.get("/api/v1/reservations", headers=auth(alice)).json()
        assert len(bob_reservations) == 1 and bob_reservations[0]["target_id"] == board["id"]
        assert alice_reservations == []


def test_scheduler_expires_warns_and_purges(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        admin = bootstrap(client)
        alice = create_user(client, admin, "alice")
        board = _target(client, admin, "B1")
        soon = reserve(client, alice, board["id"], minutes=5)
        with db_factory() as db:
            stats = run_maintenance(db)
            assert stats["expiry_warnings"] == 1
            assert run_maintenance(db)["expiry_warnings"] == 0  # once only
            reservation = db.get(Reservation, soon["id"])
            reservation.ends_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
            assert run_maintenance(db)["reservations_expired"] == 1
        kinds = [item["kind"] for item in client.get("/api/v1/notifications", headers=auth(alice)).json()]
        assert sorted(kinds) == ["reservation.expired", "reservation.expiring"]


class _Hook(BaseHTTPRequestHandler):
    received: list = []

    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Hook.received.append((dict(self.headers), body))
        self.send_response(204)
        self.end_headers()

    def log_message(self, *_args):
        return


def test_webhooks_deliver_signed_events_and_hide_secrets(tmp_path, monkeypatch):
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Hook)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _Hook.received = []
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            admin = bootstrap(client)
            alice = create_user(client, admin, "alice")
            url = f"http://127.0.0.1:{server.server_port}/hook"
            saved = client.put(
                "/api/v1/settings/webhooks",
                json={"webhooks": [{"name": "ci", "url": url, "events": ["reservation.created"], "secret": "s3cret"}]},
                headers=auth(admin),
            )
            assert saved.status_code == 200
            hook = saved.json()["webhooks"][0]
            assert hook["secret"] == "********"
            assert client.get("/api/v1/settings/webhooks", headers=auth(alice)).status_code == 403

            # Re-saving with the mask keeps the stored secret.
            client.put("/api/v1/settings/webhooks", json={"webhooks": [hook]}, headers=auth(admin))
            reserve(client, alice, _target(client, admin, "B1")["id"])
            deadline = time.monotonic() + 5
            while not _Hook.received and time.monotonic() < deadline:
                time.sleep(0.05)
            raw_headers, body = _Hook.received[0]
            headers = {key.lower(): value for key, value in raw_headers.items()}
            payload = json.loads(body)
            assert payload["event"] == "reservation.created" and payload["data"]["user_id"] == "alice"
            expected = hmac.new(b"s3cret", body, hashlib.sha256).hexdigest()
            assert headers["x-targethub-signature"] == f"sha256={expected}"

            assert client.post(f"/api/v1/settings/webhooks/{hook['id']}/test", headers=auth(admin)).status_code == 200
            bad = client.put(
                "/api/v1/settings/webhooks",
                json={"webhooks": [{"name": "x", "url": url, "events": ["nope"]}]},
                headers=auth(admin),
            )
            assert bad.status_code == 422
    finally:
        server.shutdown()


def test_api_timestamps_always_carry_utc_offset(tmp_path, monkeypatch):
    """SQLite drops offsets; clients must still receive unambiguous UTC times."""
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        board = _target(client, admin, "B1")
        reservation = reserve(client, admin, board["id"])
        for value in (board["created_at"], reservation["starts_at"], reservation["ends_at"]):
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            assert parsed.utcoffset() == timedelta(0), value
        listed = client.get("/api/v1/reservations", headers=auth(admin)).json()[0]
        assert datetime.fromisoformat(listed["ends_at"].replace("Z", "+00:00")).tzinfo is not None


def test_waitlist_entry_lookup_shows_fulfilment(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob = create_user(client, admin, "alice"), create_user(client, admin, "bob")
        board = _target(client, admin, "B1")
        held = reserve(client, alice, board["id"])
        entry = client.post("/api/v1/waitlist", json={"target_id": board["id"], "duration_minutes": 30}, headers=auth(bob)).json()
        assert client.get(f"/api/v1/waitlist/{entry['id']}", headers=auth(alice)).status_code == 404
        client.post(f"/api/v1/reservations/{held['id']}/release", headers=auth(alice))
        looked_up = client.get(f"/api/v1/waitlist/{entry['id']}", headers=auth(bob)).json()
        assert looked_up["status"] == "fulfilled" and looked_up["reservation_id"]


def test_waitlist_overview_groups_by_target_with_queue_positions(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice, bob, cara = (
            create_user(client, admin, "alice"),
            create_user(client, admin, "bob"),
            create_user(client, admin, "cara"),
        )
        board_a = _target(client, admin, "BOARD-A")
        board_b = _target(client, admin, "BOARD-B")
        held = reserve(client, alice, board_a["id"])
        held_b = reserve(client, bob, board_b["id"])

        first = client.post(
            "/api/v1/waitlist",
            json={"target_id": board_a["id"], "duration_minutes": 30},
            headers=auth(bob),
        )
        second = client.post(
            "/api/v1/waitlist",
            json={"target_id": board_a["id"], "duration_minutes": 45},
            headers=auth(cara),
        )
        third = client.post(
            "/api/v1/waitlist",
            json={"target_id": board_b["id"], "duration_minutes": 20},
            headers=auth(cara),
        )
        assert first.status_code == 201 and second.status_code == 201 and third.status_code == 201

        overview = client.get("/api/v1/waitlist/overview", headers=auth(bob))
        assert overview.status_code == 200
        rows = overview.json()
        targets = {row["target_id"]: row for row in rows}
        assert set(targets) == {board_a["id"], board_b["id"]}
        board_a_row = targets[board_a["id"]]
        board_b_row = targets[board_b["id"]]
        assert board_a_row["target_name"] == "BOARD-A"
        assert board_a_row["current_owner"] == "alice"
        assert board_a_row["current_reservation_ends_at"] == held["ends_at"]
        assert board_a_row["estimated_available_at"]
        assert "approximate" in board_a_row["estimate_note"]
        assert [entry["user_id"] for entry in board_a_row["queue"]] == ["bob", "cara"]
        assert [entry["position"] for entry in board_a_row["queue"]] == [1, 2]
        assert [entry["duration_minutes"] for entry in board_a_row["queue"]] == [30, 45]

        assert board_b_row["target_name"] == "BOARD-B"
        assert board_b_row["current_owner"] == "bob"
        assert board_b_row["current_reservation_ends_at"] == held_b["ends_at"]
        assert board_b_row["estimated_available_at"]
        assert board_b_row["queue"][0]["user_id"] == "cara"
        assert board_b_row["queue"][0]["position"] == 1


def test_agent_liveness_transitions_are_announced_once(tmp_path, monkeypatch):
    from app.models.agent import Agent
    from app.services.notifier import Notifier

    events: list[str] = []
    monkeypatch.setattr(Notifier, "broadcast", lambda self, event, message, data=None: events.append(event) or 1)
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin = bootstrap(client)
        agent_id, credential = enroll_agent(client, admin, "pi-01")
        heartbeat(client, agent_id, credential, [])
        assert events == []

        with session_local() as db:
            agent = db.get(Agent, agent_id)
            agent.last_seen_at = datetime.now(UTC) - timedelta(minutes=5)
            db.commit()
        # Listing agents notices the stale heartbeat first; the scheduler must not announce it again.
        assert client.get("/api/v1/agents", headers=auth(admin)).json()[0]["status"] == "offline"
        with session_local() as db:
            run_maintenance(db)
        assert events == ["agent.offline"]

        heartbeat(client, agent_id, credential, [])
        heartbeat(client, agent_id, credential, [])
        assert events == ["agent.offline", "agent.online"]
