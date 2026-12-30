from __future__ import annotations

import copy
import importlib.util
from pathlib import Path

import pytest
from cryptography.exceptions import InvalidTag

from app.services.agent_config_service import derive_config_signing_key
from app.services.terminal_auth_service import TerminalAuthService

AGENT_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"
)


@pytest.fixture(scope="module")
def agent_module():
    spec = importlib.util.spec_from_file_location("targethub_terminal_auth", AGENT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_terminal_envelope_round_trips_only_for_bound_identity(agent_module):
    auth = {"username": "root", "method": "password", "password": "test-password"}
    envelope = TerminalAuthService.seal(
        agent_id="agent-1",
        session_id="session-1",
        resource_id="resource-1",
        protocol="ssh",
        auth=auth,
    )
    assert envelope is not None
    assert "test-password" not in str(envelope)
    payload = {
        "session_id": "session-1",
        "resource_id": "resource-1",
        "params": {
            "transport": "terminal",
            "protocol": "ssh",
            "auth": envelope,
        },
    }
    config = {
        "agent_id": "agent-1",
        "config_signing_key": derive_config_signing_key("agent-1"),
    }
    assert agent_module._terminal_auth_body(config, payload) == auth
    with pytest.raises(InvalidTag):
        agent_module._terminal_auth_body(
            {**config, "agent_id": "agent-2"}, payload
        )
    tampered = copy.deepcopy(payload)
    ciphertext = tampered["params"]["auth"]["ciphertext_b64"]
    tampered["params"]["auth"]["ciphertext_b64"] = (
        ("A" if ciphertext[:1] != "A" else "B") + ciphertext[1:]
    )
    with pytest.raises(InvalidTag):
        agent_module._terminal_auth_body(config, tampered)


def test_terminal_auth_rejects_unbounded_and_extra_fields():
    with pytest.raises(Exception, match="unsupported fields"):
        TerminalAuthService.validate(
            "ssh",
            {
                "username": "root",
                "method": "password",
                "password": "secret",
                "prompt": "poison",
            },
        )
    with pytest.raises(Exception, match="4096"):
        TerminalAuthService.validate(
            "ssh",
            {"username": "root", "method": "password", "password": "x" * 4097},
        )
    with pytest.raises(Exception, match="does not accept"):
        TerminalAuthService.validate("telnet", {"password": "secret"})


def test_terminal_auth_accepts_prompt_mode_with_username_only():
    value = TerminalAuthService.validate(
        "ssh",
        {
            "username": "root",
            "method": "prompt",
        },
    )
    assert value == {"username": "root", "method": "prompt"}
