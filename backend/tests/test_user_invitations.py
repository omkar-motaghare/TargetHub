"""Invite-only registration: scope, token secrecy, one-time acceptance and audit."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.core.rate_limit import registration_limiter
from app.db.models.invitation import UserInvitation
from app.services.auth_service import AuthService
from tests.helpers import api_client, auth, bootstrap


@pytest.fixture(autouse=True)
def clear_registration_limiter():
    registration_limiter.clear()
    yield
    registration_limiter.clear()


def _create_invitation(client, admin_token, **overrides):
    body = {
        "email": "new.user@example.com",
        "display_name": "New User",
        "role": "user",
        "expires_hours": 72,
    }
    body.update(overrides)
    response = client.post("/api/v1/auth/invitations", json=body, headers=auth(admin_token))
    assert response.status_code == 201, response.text
    return response.json()


def test_admin_invitation_stores_only_hmac_and_lists_without_secret(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        admin = bootstrap(client)
        created = _create_invitation(client, admin)
        raw_token = created["token"]
        assert raw_token.startswith("thi_")
        assert "/app/register?token=" in created["registration_url"]

        listed = client.get("/api/v1/auth/invitations", headers=auth(admin))
        assert listed.status_code == 200
        assert listed.json()[0]["email"] == "new.user@example.com"
        assert "token" not in listed.json()[0] and "token_hash" not in listed.json()[0]

        with db_factory() as db:
            record = db.get(UserInvitation, created["id"])
            assert record is not None
            assert record.token_hash != raw_token
            assert record.token_hash == AuthService(db)._digest(raw_token)
            assert raw_token not in record.token_hash


def test_invitation_management_requires_admin(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        ordinary = client.post(
            "/api/v1/auth/users",
            json={"username": "ordinary", "password": "Ordinary123!", "roles": ["user"]},
            headers=auth(admin),
        )
        assert ordinary.status_code == 200
        login = client.post(
            "/api/v1/auth/token",
            data={"username": "ordinary", "password": "Ordinary123!"},
        ).json()["access_token"]
        body = {
            "email": "denied@example.com",
            "display_name": "Denied",
            "role": "viewer",
            "expires_hours": 24,
        }
        assert client.post("/api/v1/auth/invitations", json=body, headers=auth(login)).status_code == 403
        assert client.get("/api/v1/auth/invitations", headers=auth(login)).status_code == 403


def test_public_inspect_and_accept_apply_locked_scope(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        created = _create_invitation(client, admin, role="viewer")
        inspected = client.get(
            "/api/v1/auth/invitations/inspect",
            params={"token": created["token"]},
        )
        assert inspected.status_code == 200
        assert inspected.json()["email"] == "new.user@example.com"
        assert inspected.json()["display_name"] == "New User"
        assert inspected.json()["role"] == "viewer"

        registered = client.post(
            "/api/v1/auth/register",
            json={"token": created["token"], "username": "new_user", "password": "Strongpass123!"},
        )
        assert registered.status_code == 201
        assert registered.json()["roles"] == ["viewer"]
        assert registered.json()["email"] == "new.user@example.com"
        assert registered.json()["display_name"] == "New User"
        assert client.post(
            "/api/v1/auth/register",
            json={"token": created["token"], "username": "other_user", "password": "Strongpass123!"},
        ).status_code == 410


def test_invitation_acceptance_is_race_safe(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        admin = bootstrap(client)
        created = _create_invitation(client, admin)
        barrier = threading.Barrier(2)

        def accept(username):
            barrier.wait()
            return client.post(
                "/api/v1/auth/register",
                json={
                    "token": created["token"],
                    "username": username,
                    "password": "Strongpass123!",
                },
            ).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            statuses = list(pool.map(accept, ["race_one", "race_two"]))
        assert sorted(statuses) == [201, 410]
        with db_factory() as db:
            assert db.query(UserInvitation).filter(UserInvitation.id == created["id"]).one().used_at is not None


def test_invalid_registration_does_not_consume_invitation(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        created = _create_invitation(client, admin)
        bad_username = client.post(
            "/api/v1/auth/register",
            json={"token": created["token"], "username": "not valid", "password": "Strongpass123!"},
        )
        assert bad_username.status_code == 400
        inspected = client.get(
            "/api/v1/auth/invitations/inspect",
            params={"token": created["token"]},
        )
        assert inspected.status_code == 200


def test_revoked_and_expired_invitations_are_unavailable(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, db_factory):
        admin = bootstrap(client)
        revoked = _create_invitation(client, admin, email="revoked@example.com")
        response = client.delete(
            f"/api/v1/auth/invitations/{revoked['id']}",
            headers=auth(admin),
        )
        assert response.status_code == 204
        assert client.get(
            "/api/v1/auth/invitations/inspect",
            params={"token": revoked["token"]},
        ).status_code == 404

        expired = _create_invitation(client, admin, email="expired@example.com")
        with db_factory() as db:
            record = db.get(UserInvitation, expired["id"])
            record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
            db.commit()
        assert client.get(
            "/api/v1/auth/invitations/inspect",
            params={"token": expired["token"]},
        ).status_code == 404


def test_registration_is_rate_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "registration_max_attempts", 2)
    with api_client(tmp_path, monkeypatch) as (client, _db):
        for _ in range(2):
            response = client.post(
                "/api/v1/auth/register",
                json={
                    "token": "thi_" + "x" * 40,
                    "username": "candidate",
                    "password": "Strongpass123!",
                },
            )
            assert response.status_code == 410
        limited = client.post(
            "/api/v1/auth/register",
            json={
                "token": "thi_" + "x" * 40,
                "username": "candidate",
                "password": "Strongpass123!",
            },
        )
        assert limited.status_code == 429
        assert limited.headers["retry-after"]


def test_invitation_lifecycle_is_audited(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        accepted = _create_invitation(client, admin, email="accepted@example.com")
        client.post(
            "/api/v1/auth/register",
            json={"token": accepted["token"], "username": "accepted_user", "password": "Strongpass123!"},
        )
        revoked = _create_invitation(client, admin, email="audit-revoked@example.com")
        client.delete(f"/api/v1/auth/invitations/{revoked['id']}", headers=auth(admin))
        actions = [entry["action"] for entry in client.get("/api/v1/audit", headers=auth(admin)).json()]
        assert "user_invitation.create" in actions
        assert "user_invitation.accept" in actions
        assert "user_invitation.revoke" in actions
