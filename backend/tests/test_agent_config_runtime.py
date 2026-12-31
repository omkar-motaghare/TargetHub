import base64
import copy
import hashlib
import hmac
import importlib.util
import os
from pathlib import Path

import pytest


def _load_runtime():
    path = (
        Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"
    )
    spec = importlib.util.spec_from_file_location("targethub_config_runtime", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _config():
    key = base64.urlsafe_b64encode(b"k" * 32).rstrip(b"=").decode()
    return {
        "targethub_url": "https://hub.example.test",
        "agent_id": "agent-1",
        "credential": "agent-credential",
        "config_signing_key": key,
        "resources": [
            {
                "resource_key": "local:serial",
                "resource_type": "serial",
                "display_name": "Local serial",
                "metadata": {"path": "/dev/ttyUSB0"},
            }
        ],
        "managed_tunnel_destinations": [
            {"host": "192.168.50.21", "port": 22, "protocol": "tcp"}
        ],
        "allowed_profiles": {
            "gdb-local": {
                "resource_type": "tunnel",
                "host": "127.0.0.1",
                "port": 3333,
                "command": ["openocd", "-f", "local.cfg"],
            },
        },
    }


def _managed(resources=None):
    return {
        "schema_version": 1,
        "resources": resources
        or [
            {
                "resource_key": "tunnel:board-ssh",
                "resource_type": "tunnel",
                "display_name": "Board SSH",
                "metadata": {
                    "host": "192.168.50.21",
                    "port": 22,
                    "protocol": "tcp",
                },
            }
        ],
    }


def _signed(runtime, config, managed=None, version=1):
    desired = managed or _managed()
    envelope = {
        "agent_id": config["agent_id"],
        "version": version,
        "schema_version": 1,
        "config": desired,
        "config_sha256": hashlib.sha256(runtime.canonical_json(desired)).hexdigest(),
        "issued_at": "2026-12-25T08:00:00Z",
    }
    encoded = config["config_signing_key"]
    key = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
    signature = hmac.new(key, runtime.canonical_json(envelope), hashlib.sha256).hexdigest()
    return {"envelope": envelope, "signature": f"hmac-sha256:{signature}"}


class Router:
    def __init__(self, config):
        self.config = copy.deepcopy(config)
        self.ready = True

    def set_config(self, config):
        self.config = copy.deepcopy(config)

    def set_managed_ready(self, ready):
        self.ready = ready


def test_runtime_verifies_agent_binding_digest_and_strict_schema():
    runtime = _load_runtime()
    config = _config()
    signed = _signed(runtime, config)
    assert runtime.verify_signed_managed_config(signed, config)["version"] == 1

    tampered = copy.deepcopy(signed)
    tampered["envelope"]["config"]["resources"][0]["metadata"]["port"] = 23
    with pytest.raises(runtime.ManagedConfigValidationError, match="digest"):
        runtime.verify_signed_managed_config(tampered, config)

    forged = copy.deepcopy(signed)
    forged["envelope"]["config"]["resources"][0]["metadata"] = {
        "profile_id": "x",
        "command": ["id"],
    }
    with pytest.raises(runtime.ManagedConfigValidationError, match="metadata|digest"):
        runtime.verify_signed_managed_config(forged, config)

    other = copy.deepcopy(config)
    other["agent_id"] = "agent-2"
    with pytest.raises(runtime.ManagedConfigValidationError, match="different Agent"):
        runtime.verify_signed_managed_config(signed, other)

    with pytest.raises(runtime.ManagedConfigValidationError, match="signature"):
        runtime.verify_signed_managed_config(
            {**signed, "signature": "hmac-sha256:" + "0" * 64}, config
        )


def test_runtime_resolves_only_local_policy_and_preserves_local_secrets(tmp_path, monkeypatch):
    runtime = _load_runtime()
    config = _config()
    path = tmp_path / "agent.json"
    runtime.save_config(path, config)
    reports = []
    monkeypatch.setattr(
        runtime,
        "report_managed_apply",
        lambda *_args, **kwargs: reports.append(kwargs) or {"status": "applied"},
    )
    router = Router(config)
    desired = _managed(
        [
            {
                "resource_key": "tunnel:gdb",
                "resource_type": "tunnel",
                "display_name": "GDB",
                "metadata": {"profile_id": "gdb-local"},
            },
        ]
    )

    assert runtime.apply_signed_managed_config(
        config, path, _signed(runtime, config, desired), router
    )
    assert router.ready is True
    resolved = runtime.resolve_managed_resources(config)
    assert resolved[0]["metadata"]["host"] == "127.0.0.1"
    assert config["credential"] == "agent-credential"
    assert config["config_signing_key"]
    persisted = runtime.load_config(path)
    assert persisted["resources"][0]["resource_key"] == "local:serial"
    assert persisted["allowed_profiles"] == _config()["allowed_profiles"]
    assert persisted["managed_config"] == desired
    if os.name != "nt":
        assert (os.stat(path).st_mode & 0o777) == 0o600

    discovered = runtime.discover_resources(config)
    managed_public = [item for item in discovered if item["resource_key"] == "tunnel:gdb"]
    assert managed_public[0]["metadata"] == {"profile_id": "gdb-local"}
    assert "command" not in repr(discovered)
    assert runtime.summarize_profiles(config) == [
        {"profile_id": "gdb-local", "resource_type": "tunnel"}
    ]


def test_runtime_rejects_unapproved_destination_profile_and_collision(tmp_path, monkeypatch):
    runtime = _load_runtime()
    config = _config()
    path = tmp_path / "agent.json"
    runtime.save_config(path, config)
    reports = []
    monkeypatch.setattr(
        runtime,
        "report_managed_apply",
        lambda _config, _version, status, _digest, message, **_kwargs: reports.append(
            (status, message)
        )
        or {},
    )

    unapproved = _managed(
        [
            {
                "resource_key": "tunnel:wrong",
                "resource_type": "tunnel",
                "display_name": "Wrong",
                "metadata": {"host": "10.0.0.9", "port": 23, "protocol": "tcp"},
            }
        ]
    )
    assert not runtime.apply_signed_managed_config(
        config, path, _signed(runtime, config, unapproved), request_timeout=1
    )
    assert "managed_config" not in config
    assert reports[-1][0] == "failed"

    unknown = _managed(
        [
            {
                "resource_key": "deploy:missing",
                "resource_type": "deploy",
                "display_name": "Missing",
                "metadata": {"profile_id": "not-local"},
            }
        ]
    )
    with pytest.raises(runtime.ManagedConfigValidationError, match="removed resource type"):
        runtime.resolve_managed_resources(config, unknown)

    collision = _managed(
        [
            {
                "resource_key": "local:serial",
                "resource_type": "tunnel",
                "display_name": "Collision",
                "metadata": {
                    "host": "192.168.50.21",
                    "port": 22,
                    "protocol": "tcp",
                },
            }
        ]
    )
    with pytest.raises(runtime.ManagedConfigValidationError, match="collides"):
        runtime.resolve_managed_resources(config, collision)


def test_runtime_migrates_legacy_deploy_resources_and_managed_markers(
    tmp_path, monkeypatch
):
    runtime = _load_runtime()
    config = _config()
    legacy_managed = _managed(
        [
            {
                "resource_key": "tunnel:board-ssh",
                "resource_type": "tunnel",
                "display_name": "Board SSH",
                "metadata": {
                    "host": "192.168.50.21",
                    "port": 22,
                    "protocol": "tcp",
                },
            },
            {
                "resource_key": "deploy:legacy",
                "resource_type": "deploy",
                "display_name": "Legacy deploy",
                "metadata": {"profile_id": "legacy"},
            },
            {
                "resource_key": "sim://board",
                "resource_type": "serial",
                "display_name": "Legacy virtual board",
                "metadata": {"simulated": True},
            },
        ]
    )
    config["resources"].append(
        {
            "resource_key": "deploy:local",
            "resource_type": "deploy",
            "display_name": "Local deploy",
            "metadata": {},
        }
    )
    config["resources"].append(
        {
            "resource_key": "sim://local-board",
            "resource_type": "serial",
            "display_name": "Local virtual board",
            "metadata": {"simulated": True},
        }
    )
    config["allowed_profiles"]["legacy-deploy"] = {
        "resource_type": "deploy",
        "command": ["legacy-deploy"],
    }
    config["managed_config"] = legacy_managed
    config["managed_applied_version"] = 7
    config["managed_applied_digest"] = runtime._config_digest(legacy_managed)
    path = tmp_path / "agent.json"
    runtime.save_config(path, config)
    paths = runtime._managed_paths(path)
    runtime._write_secure_json(
        paths["active"],
        {
            "version": config["managed_applied_version"],
            "digest": config["managed_applied_digest"],
        },
    )
    runtime._write_secure_json(
        paths["candidate"],
        config,
    )
    runtime._write_secure_json(
        paths["journal"],
        {
            "state": "pending",
            "old_version": 6,
            "old_digest": "previous",
            "new_version": 7,
            "new_digest": config["managed_applied_digest"],
        },
    )
    reports = []
    monkeypatch.setattr(
        runtime,
        "report_managed_apply",
        lambda *_args, **kwargs: reports.append(kwargs) or {"status": "applied"},
    )

    migrated = runtime.load_config(path)
    assert all(
        item["resource_type"] != "deploy"
        and not str(item["resource_key"]).startswith("sim://")
        for item in migrated["resources"] + migrated["managed_config"]["resources"]
    )
    assert "legacy-deploy" not in migrated["allowed_profiles"]
    assert runtime.reconcile_managed_config(migrated, path, request_timeout=1) is True
    assert runtime.resolve_managed_resources(migrated)[0]["resource_key"] == (
        "tunnel:board-ssh"
    )
    assert not paths["journal"].exists()
    assert runtime._config_active_version(path) == 7
    assert runtime.load_config(path)["managed_applied_digest"] == runtime._config_digest(
        migrated["managed_config"]
    )
    assert reports[-1]["request_timeout"] == 1


def test_runtime_allows_centrally_managed_private_tunnel_without_local_json(monkeypatch):
    runtime = _load_runtime()
    config = _config()
    config.pop("managed_tunnel_destinations")
    desired = _managed(
        [
            {
                "resource_key": "tunnel:board-private",
                "resource_type": "tunnel",
                "display_name": "Private board SSH",
                "metadata": {"host": "192.168.100.50", "port": 22, "protocol": "tcp"},
            }
        ]
    )

    resolved = runtime.resolve_managed_resources(config, desired)

    assert resolved[0]["metadata"] == {
        "host": "192.168.100.50",
        "port": 22,
        "protocol": "tcp",
    }


def test_runtime_validates_terminal_managed_protocols_and_pins():
    runtime = _load_runtime()
    pin = "SHA256:" + "A" * 43
    desired = _managed(
        [
            {
                "resource_key": "tunnel:ssh",
                "resource_type": "tunnel",
                "display_name": "SSH",
                "metadata": {
                    "host": "192.168.100.51",
                    "port": 22,
                    "protocol": "ssh",
                    "host_key_sha256": pin,
                },
            },
            {
                "resource_key": "tunnel:telnet",
                "resource_type": "tunnel",
                "display_name": "Telnet",
                "metadata": {
                    "host": "192.168.100.52",
                    "port": 23,
                    "protocol": "telnet",
                },
            },
        ]
    )
    resolved = runtime.resolve_managed_resources({"resources": []}, desired)
    assert resolved[0]["metadata"]["host_key_sha256"] == pin
    assert resolved[1]["metadata"]["protocol"] == "telnet"

    missing_pin = _managed(
        [
            {
                "resource_key": "tunnel:ssh",
                "resource_type": "tunnel",
                "display_name": "SSH",
                "metadata": {
                    "host": "192.168.100.51",
                    "port": 22,
                    "protocol": "ssh",
                },
            }
        ]
    )
    with pytest.raises(runtime.ManagedConfigValidationError, match="fingerprint"):
        runtime.resolve_managed_resources({"resources": []}, missing_pin)


@pytest.mark.parametrize("host", ["127.0.0.1", "169.254.1.2", "8.8.8.8", "board.example.test"])
def test_runtime_still_rejects_non_private_direct_tunnel_hosts(host):
    runtime = _load_runtime()
    config = _config()
    config.pop("managed_tunnel_destinations")
    desired = _managed(
        [
            {
                "resource_key": "tunnel:unsafe",
                "resource_type": "tunnel",
                "display_name": "Unsafe",
                "metadata": {"host": host, "port": 22, "protocol": "tcp"},
            }
        ]
    )

    with pytest.raises(runtime.ManagedConfigValidationError, match="not locally approved"):
        runtime.resolve_managed_resources(config, desired)


@pytest.mark.parametrize("stage", ["before_swap", "after_swap", "active_marked", "report_acknowledged"])
def test_runtime_reconciles_crash_boundaries(tmp_path, monkeypatch, stage):
    runtime = _load_runtime()
    config = _config()
    path = tmp_path / "agent.json"
    runtime.save_config(path, config)
    router = Router(config)
    signed = _signed(runtime, config)
    original_checkpoint = runtime._managed_checkpoint

    def crash(current):
        if current == stage:
            raise KeyboardInterrupt(current)

    monkeypatch.setattr(runtime, "_managed_checkpoint", crash)
    monkeypatch.setattr(
        runtime, "report_managed_apply", lambda *_args, **_kwargs: {"status": "applied"}
    )
    with pytest.raises(KeyboardInterrupt):
        runtime.apply_signed_managed_config(config, path, signed, router)

    monkeypatch.setattr(runtime, "_managed_checkpoint", original_checkpoint)
    restarted = runtime.load_config(path)
    ready = runtime.reconcile_managed_config(restarted, path, request_timeout=1)
    if stage in {"before_swap", "after_swap"}:
        assert ready is True
        assert "managed_config" not in restarted
    else:
        assert ready is True
        assert restarted["managed_applied_version"] == 1
    assert "credential" in restarted
    assert "config_signing_key" in restarted


def test_runtime_refuses_symlink_config_replacement(tmp_path):
    runtime = _load_runtime()
    target = tmp_path / "real.json"
    target.write_text("{}", encoding="utf-8")
    link = tmp_path / "agent.json"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="linked path"):
        runtime.save_config(link, {"credential": "secret"})
    assert target.read_text(encoding="utf-8") == "{}"


def test_config_sync_retries_active_pending_report_before_new_pull(tmp_path, monkeypatch):
    runtime = _load_runtime()
    config = _config()
    path = tmp_path / "agent.json"
    runtime.save_config(path, config)
    router = Router(config)
    signed = _signed(runtime, config)

    def unavailable(*_args, **_kwargs):
        raise RuntimeError("offline")

    monkeypatch.setattr(runtime, "report_managed_apply", unavailable)
    assert not runtime.apply_signed_managed_config(config, path, signed, router)
    assert router.ready is False
    assert runtime._managed_paths(path)["journal"].exists()

    reports = []
    monkeypatch.setattr(
        runtime,
        "report_managed_apply",
        lambda *_args, **kwargs: reports.append(kwargs) or {"status": "applied"},
    )
    monkeypatch.setattr(runtime, "pull_managed_config", lambda *_args, **_kwargs: None)
    assert not runtime.sync_managed_config(config, path, router, request_timeout=1)
    assert router.ready is True
    assert not runtime._managed_paths(path)["journal"].exists()
    assert len(reports) == 1


def test_windows_managed_state_is_restricted_before_replacement(tmp_path, monkeypatch):
    runtime = _load_runtime()
    config = _config()
    path = tmp_path / "agent.json"
    acl_commands = []

    class Result:
        returncode = 0
        stdout = ""

    def inspect_acl(command, **_kwargs):
        acl_commands.append(command)
        return Result()

    runtime.IS_WINDOWS = True
    monkeypatch.setattr(runtime.subprocess, "run", inspect_acl)
    monkeypatch.setattr(runtime, "report_managed_apply", lambda *_args, **_kwargs: {})
    runtime.save_config(path, config)
    runtime.apply_signed_managed_config(
        config, path, _signed(runtime, config), Router(config), request_timeout=1
    )

    assert acl_commands
    assert all(command[:3] == ["icacls", command[1], "/inheritance:r"] for command in acl_commands)
    assert all("SYSTEM:F" in command and "Administrators:F" in command for command in acl_commands)
    restricted_paths = [command[1] for command in acl_commands]
    assert any(".managed-backup.json" in path for path in restricted_paths)
    assert any(".managed-candidate.json" in path for path in restricted_paths)
    assert any(".managed-journal.json" in path for path in restricted_paths)
    assert any(".managed-active.json" in path for path in restricted_paths)
