import base64
import hashlib
import hmac
import json

import pytest
from pydantic import ValidationError

from app.models.agent_config import AgentConfigApply, AgentConfigVersion
from app.models.audit import AuditLog
from app.schemas.agent import AgentConfigUpdate
from app.services.audit_service import AuditService
from tests.helpers import api_client, auth, bootstrap, create_user

DIRECT = {
    "resource_key": "tunnel:board-ssh",
    "resource_type": "tunnel",
    "display_name": "Board SSH",
    "metadata": {"host": "192.168.50.21", "port": 22, "protocol": "tcp"},
}


def _enroll(client, admin_token, name="config-agent"):
    enrollment = client.post(
        "/api/v1/agents/enrollments",
        json={"agent_name": name},
        headers=auth(admin_token),
    )
    assert enrollment.status_code == 201
    response = client.post(
        "/api/v1/agents/enroll",
        json={"token": enrollment.json()["token"], "hostname": "lab-host"},
    )
    assert response.status_code == 200
    return response.json()


def _publish(client, token, agent_id, expected_version=0):
    return client.put(
        f"/api/v1/agents/{agent_id}/config",
        json={
            "expected_version": expected_version,
            "config": {"schema_version": 1, "resources": [DIRECT]},
        },
        headers=auth(token),
    )


def test_managed_config_schema_rejects_unmanaged_fields():
    base = {
        "expected_version": 0,
        "config": {"schema_version": 1, "resources": [DIRECT]},
    }
    valid = AgentConfigUpdate.model_validate(base)
    assert valid.config.resources[0].resource_type == "tunnel"
    for protocol in ("ssh", "telnet"):
        metadata = {"host": "192.168.50.21", "port": 22, "protocol": protocol}
        if protocol == "ssh":
            metadata["host_key_sha256"] = "SHA256:" + "A" * 43
        AgentConfigUpdate.model_validate(
            {
                "expected_version": 0,
                "config": {
                    "schema_version": 1,
                    "resources": [{**DIRECT, "metadata": metadata}],
                },
            }
        )

    invalid_resources = [
        {**DIRECT, "command": "sh -c ignored"},
        {**DIRECT, "metadata": {**DIRECT["metadata"], "command": ["id"]}},
        {**DIRECT, "metadata": {"host": "x", "port": 0, "protocol": "tcp"}},
        {**DIRECT, "metadata": {"host": "x", "port": 22, "protocol": "udp"}},
        {**DIRECT, "metadata": {"host": "x", "port": 22, "protocol": "ssh"}},
        {
            **DIRECT,
            "metadata": {
                "host": "x",
                "port": 22,
                "protocol": "telnet",
                "host_key_sha256": "SHA256:" + "A" * 43,
            },
        },
        {**DIRECT, "resource_type": "power"},
        {**DIRECT, "resource_type": "serial"},
        {**DIRECT, "display_name": " "},
    ]
    for resource in invalid_resources:
        with pytest.raises(ValidationError):
            AgentConfigUpdate.model_validate(
                {
                    "expected_version": 0,
                    "config": {"schema_version": 1, "resources": [resource]},
                }
            )


def test_managed_file_schemas_reject_secrets_traversal_and_bad_passive_ranges():
    ftp = {
        "resource_key": "ftp:board",
        "resource_type": "ftp",
        "display_name": "Board FTP",
        "metadata": {
            "host": "192.168.50.21",
            "port": 21,
            "passive_port_min": 5000,
            "passive_port_max": 5010,
            "root": "/srv/board",
        },
    }
    sftp = {
        "resource_key": "sftp:board",
        "resource_type": "sftp",
        "display_name": "Board SFTP",
        "metadata": {
            "host": "192.168.50.21",
            "port": 22,
            "root": "/srv/board",
            "host_key_sha256": "SHA256:" + "A" * 43,
        },
    }
    valid = AgentConfigUpdate.model_validate(
        {
            "expected_version": 0,
            "config": {"schema_version": 1, "resources": [ftp, sftp]},
        }
    )
    assert {item.resource_type for item in valid.config.resources} == {"ftp", "sftp"}
    for invalid in (
        {**ftp, "metadata": {**ftp["metadata"], "password": "secret"}},
        {
            **ftp,
            "metadata": {
                **ftp["metadata"],
                "passive_port_min": 5011,
                "passive_port_max": 5000,
            },
        },
        {**ftp, "metadata": {**ftp["metadata"], "root": "/srv/../secret"}},
        {**sftp, "metadata": {**sftp["metadata"], "private_key": "secret"}},
    ):
        with pytest.raises(ValidationError):
            AgentConfigUpdate.model_validate(
                {
                    "expected_version": 0,
                    "config": {"schema_version": 1, "resources": [invalid]},
                }
            )


def test_config_protocol_publish_pull_apply_and_audit(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin_token = bootstrap(client)
        enrolled = _enroll(client, admin_token)
        agent_id = enrolled["agent"]["id"]
        credential = enrolled["credential"]
        signing_key = enrolled["config_signing_key"]
        assert "config_signing_key" not in enrolled["agent"]

        published = _publish(client, admin_token, agent_id)
        assert published.status_code == 200, published.text
        state = published.json()
        assert state["desired_version"] == 1
        assert state["apply"]["status"] == "pending"

        pull = client.post(
            f"/api/v1/agents/{agent_id}/config/pull",
            json={"applied_version": 0},
            headers=auth(credential),
        )
        assert pull.status_code == 200, pull.text
        signed = pull.json()["config"]
        envelope_bytes = json.dumps(
            signed["envelope"],
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode()
        key = base64.urlsafe_b64decode(signing_key + "=" * (-len(signing_key) % 4))
        expected = hmac.new(key, envelope_bytes, hashlib.sha256).hexdigest()
        assert hmac.compare_digest(signed["signature"], f"hmac-sha256:{expected}")

        changed = dict(signed["envelope"])
        changed["version"] = 2
        assert changed["version"] != signed["envelope"]["version"]

        report = {
            "version": 1,
            "status": "applied",
            "message": "Applied safely",
            "digest": signed["envelope"]["config_sha256"],
        }
        apply = client.post(
            f"/api/v1/agents/{agent_id}/config/apply",
            json=report,
            headers=auth(credential),
        )
        assert apply.status_code == 200, apply.text
        assert apply.json()["status"] == "applied"
        replay = client.post(
            f"/api/v1/agents/{agent_id}/config/apply",
            json={**report, "message": "Managed config apply recovered"},
            headers=auth(credential),
        )
        assert replay.status_code == 200

        current = client.get(
            f"/api/v1/agents/{agent_id}/config", headers=auth(admin_token)
        )
        assert current.json()["apply"]["attempts"] == 1
        history = client.get(
            f"/api/v1/agents/{agent_id}/config/versions", headers=auth(admin_token)
        )
        assert history.status_code == 200
        assert [item["version"] for item in history.json()] == [1]
        no_change = client.post(
            f"/api/v1/agents/{agent_id}/config/pull",
            json={"applied_version": 1},
            headers=auth(credential),
        )
        assert no_change.json()["config"] is None
        stale = _publish(client, admin_token, agent_id, expected_version=0)
        assert stale.status_code == 409

        legacy_key = client.post(
            f"/api/v1/agents/{agent_id}/config/signing-key",
            headers=auth(credential),
        )
        assert legacy_key.status_code == 200
        assert legacy_key.json()["config_signing_key"] == signing_key

        listed = client.get("/api/v1/agents", headers=auth(admin_token))
        assert "config_signing_key" not in listed.text
        with session_local() as db:
            actions = [
                row.action
                for row in db.query(AuditLog)
                .filter(AuditLog.target_id == agent_id)
                .all()
            ]
            details = " ".join(
                row.detail or ""
                for row in db.query(AuditLog)
                .filter(AuditLog.target_id == agent_id)
                .all()
            )
        assert actions.count("agent.config.publish") == 1
        assert actions.count("agent.config.apply") == 1
        assert actions.count("agent.config.signing_key.issue") == 2
        assert signing_key not in details
        assert "resource" not in details


def test_config_rbac_profiles_and_digest_mismatch(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _session_local):
        admin_token = bootstrap(client)
        user_token = create_user(client, admin_token, "config-user")
        enrolled = _enroll(client, admin_token, "profile-agent")
        agent_id = enrolled["agent"]["id"]
        credential = enrolled["credential"]

        assert _publish(client, user_token, agent_id).status_code == 403
        published = _publish(client, admin_token, agent_id)
        assert published.status_code == 200
        heartbeat = client.post(
            f"/api/v1/agents/{agent_id}/heartbeat",
            json={
                "profiles": [
                    {"profile_id": "flash-stm32", "resource_type": "deploy"},
                    {"profile_id": "gdb-local", "resource_type": "tunnel"},
                ],
                "resources": [],
            },
            headers=auth(credential),
        )
        assert heartbeat.status_code == 200
        assert heartbeat.json()["profiles"] == [
            {"profile_id": "flash-stm32", "resource_type": "deploy"},
            {"profile_id": "gdb-local", "resource_type": "tunnel"},
        ]
        state = client.get(
            f"/api/v1/agents/{agent_id}/config", headers=auth(admin_token)
        )
        assert {item["profile_id"] for item in state.json()["profiles"]} == {
            "flash-stm32",
            "gdb-local",
        }

        digest = published.json()["config_sha256"]
        mismatch = client.post(
            f"/api/v1/agents/{agent_id}/config/apply",
            json={
                "version": 1,
                "status": "applied",
                "message": "no",
                "digest": "f" * 64,
            },
            headers=auth(credential),
        )
        assert mismatch.status_code == 409
        user_pull = client.post(
            f"/api/v1/agents/{agent_id}/config/pull",
            json={"applied_version": 0},
            headers=auth(user_token),
        )
        assert user_pull.status_code == 401
        cross = client.post(
            f"/api/v1/agents/{agent_id}/config/signing-key",
            headers=auth(admin_token),
        )
        assert cross.status_code == 401
        assert digest


def test_required_config_audits_roll_back_publish_apply_and_key_issue(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin_token = bootstrap(client)
        enrolled = _enroll(client, admin_token, "audit-agent")
        agent_id = enrolled["agent"]["id"]
        credential = enrolled["credential"]
        original = AuditService.stage_required

        def fail(_self, *_args, **_kwargs):
            raise RuntimeError("audit unavailable")

        monkeypatch.setattr(AuditService, "stage_required", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            _publish(client, admin_token, agent_id)
        monkeypatch.setattr(AuditService, "stage_required", original)
        with session_local() as db:
            assert db.query(AgentConfigVersion).count() == 0

        published = _publish(client, admin_token, agent_id)
        assert published.status_code == 200
        digest = published.json()["config_sha256"]
        monkeypatch.setattr(AuditService, "stage_required", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(
                f"/api/v1/agents/{agent_id}/config/apply",
                json={
                    "version": 1,
                    "status": "applied",
                    "message": "applied",
                    "digest": digest,
                },
                headers=auth(credential),
            )
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(
                f"/api/v1/agents/{agent_id}/config/signing-key",
                headers=auth(credential),
            )
        monkeypatch.setattr(AuditService, "stage_required", original)
        with session_local() as db:
            apply = db.query(AgentConfigApply).one()
            assert apply.status == "pending"
            assert apply.attempts == 0
            assert (
                db.query(AuditLog)
                .filter(AuditLog.action == "agent.config.apply")
                .count()
                == 0
            )


def test_enrollment_key_is_not_returned_when_issuance_audit_fails(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, session_local):
        admin_token = bootstrap(client)
        enrollment = client.post(
            "/api/v1/agents/enrollments",
            json={"agent_name": "failed-audit-agent"},
            headers=auth(admin_token),
        )
        assert enrollment.status_code == 201
        original = AuditService.stage_required

        def fail(_self, *_args, **_kwargs):
            raise RuntimeError("audit unavailable")

        monkeypatch.setattr(AuditService, "stage_required", fail)
        with pytest.raises(RuntimeError, match="audit unavailable"):
            client.post(
                "/api/v1/agents/enroll",
                json={"token": enrollment.json()["token"], "hostname": "lab-host"},
            )
        monkeypatch.setattr(AuditService, "stage_required", original)
        with session_local() as db:
            from app.models.agent import Agent, AgentEnrollment

            assert db.query(Agent).filter(Agent.name == "failed-audit-agent").count() == 0
            saved = db.query(AgentEnrollment).filter(
                AgentEnrollment.id == enrollment.json()["id"]
            ).one()
            assert saved.used_at is None
