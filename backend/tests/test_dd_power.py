"""DD power driver (server-hosted and Agent fallback) against the mock DD server."""

from __future__ import annotations

import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.core.config import settings
from app.providers.dd_power import DDPowerProvider, build_dd_config
from tests.helpers import api_client, auth, bootstrap, create_user, open_session, reserve

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools" / "simulators"))
import dd_mock_server  # noqa: E402

MAC = "AA:BB:CC:DD:EE:FF"


@pytest.fixture
def dd():
    state = dd_mock_server.DDState(MAC, nodes=2, endpoints=4, confirm_delay=0.2, api_key="dd-secret")
    server = dd_mock_server.serve("127.0.0.1", 0, state, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield state, f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setenv("TARGETHUB_DD_KEY", "dd-secret")


def _provider(url, **overrides):
    cfg = {
        "driver": "dd", "base_url": url, "hub_mac": MAC, "node_id": 1, "endpoint": 2,
        "api_key_env": "TARGETHUB_DD_KEY", "cycle_delay_seconds": 0.5,
        "confirm_timeout_seconds": 3, "poll_interval_seconds": 0.05,
        "allow_insecure_http": True, **overrides,
    }
    return DDPowerProvider("dd-1", build_dd_config(cfg))


def _agent_module():
    spec = importlib.util.spec_from_file_location(
        "agent_dd", ROOT / "backend" / "app" / "web" / "agent" / "targethub_agent.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_on_waits_for_device_confirmation(dd, api_key):
    state, url = dd
    provider = _provider(url)
    assert provider.execute("status").data["state"] == "off"
    result = provider.execute("on")
    assert result.success and result.data["confirmed"] is True and result.data["power"] == "on"
    assert state.endpoints[(1, 2)]["current_state"] == "ON"


def test_unconfirmed_command_is_reported_honestly(dd, api_key):
    state, url = dd
    state.disconnected.add(1)  # device never confirms
    result = _provider(url, confirm_timeout_seconds=0.3).execute("on")
    assert result.success and result.data["confirmed"] is False
    assert "not confirmed" in result.message


def test_cycle_stops_when_off_is_unconfirmed(dd, api_key):
    state, url = dd
    state.disconnected.add(1)
    state.nodes[1]["is_connected"] = False
    state.endpoints[(1, 2)]["current_state"] = "ON"

    result = _provider(url, confirm_timeout_seconds=0.1).execute("cycle")

    assert not result.success
    assert result.data["confirmed"] is False
    assert "OFF was not confirmed" in result.message
    assert [command["state"] for command in state.commands] == ["OFF"]


def test_cycle_and_reset_are_off_then_on(dd, api_key):
    state, url = dd
    provider = _provider(url)
    provider.execute("on")
    result = provider.execute("reset")
    assert result.success and result.data["state"] == "on"
    assert [cmd["state"] for cmd in state.commands] == ["ON", "OFF", "ON"]


def test_node_23_relays_6_through_10_follow_authoritative_contract(api_key):
    state = dd_mock_server.DDState(
        MAC,
        nodes=23,
        endpoints=10,
        confirm_delay=0.01,
        api_key="dd-secret",
    )
    server = dd_mock_server.serve("127.0.0.1", 0, state, quiet=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}"
        for endpoint in range(6, 11):
            provider = _provider(url, node_id=23, endpoint=endpoint)
            result = provider.execute("on")
            assert result.success, result.message
            assert result.data["confirmed"] is True
            assert result.data["node_id"] == 23
            assert result.data["endpoint"] == endpoint
            assert state.endpoints[(23, endpoint)]["current_state"] == "ON"
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.mark.parametrize(
    ("setup", "expected"),
    [
        (lambda s: setattr(s, "emergency", True), "emergency lock"),
        (lambda s: setattr(s, "fail_next", 500), "failed to publish"),
    ],
)
def test_dd_errors_are_explained(dd, api_key, setup, expected):
    state, url = dd
    setup(state)
    result = _provider(url).execute("on")
    assert not result.success and expected in result.message


def test_wrong_api_key_and_unknown_endpoint(dd, monkeypatch):
    _state, url = dd
    monkeypatch.setenv("TARGETHUB_DD_KEY", "wrong")
    assert "API key" in _provider(url).execute("status").message
    monkeypatch.setenv("TARGETHUB_DD_KEY", "dd-secret")
    assert "not found" in _provider(url, endpoint=99).execute("status").message


def test_unreachable_dd_server(api_key):
    result = _provider("http://127.0.0.1:9", timeout_seconds=1).execute("status")
    assert not result.success and "unreachable" in result.message


def test_poll_failure_is_distinct_from_unconfirmed_state(dd, api_key, monkeypatch):
    _state, url = dd
    provider = _provider(url, confirm_timeout_seconds=0.1)
    monkeypatch.setattr(
        provider,
        "_call",
        lambda method, _path, _body=None: (
            (202, {}) if method == "POST" else (_ for _ in ()).throw(urllib.error.URLError("poll failed"))
        ),
    )

    result = provider.execute("off")

    assert result.success
    assert result.data["confirmed"] is False
    assert result.data["confirmation_error"] == "DD server is unreachable: poll failed"
    assert "confirmation failed" in result.message


def test_malformed_status_response_is_a_failure(dd, api_key, monkeypatch):
    _state, url = dd
    provider = _provider(url)
    monkeypatch.setattr(provider, "_call", lambda *_args, **_kwargs: (200, {"endpoint": {}}))

    result = provider.execute("status")

    assert not result.success
    assert "malformed response" in result.message
    assert "node" in result.message


def test_status_requires_an_explicit_connected_node(dd, api_key, monkeypatch):
    state, url = dd
    provider = _provider(url)
    monkeypatch.setattr(
        provider,
        "_call",
        lambda *_args, **_kwargs: (
            200,
            {
                "endpoint": {"current_state": "ON"},
                "node": {"is_connected": None},
            },
        ),
    )

    result = provider.execute("status")

    assert not result.success
    assert "node.is_connected" in result.message


def test_missing_api_key_variable_is_reported_as_such(dd, monkeypatch):
    monkeypatch.delenv("TARGETHUB_DD_KEY", raising=False)
    _state, url = dd
    result = _provider(url).execute("on")
    assert not result.success
    assert result.message == "DD API key environment variable 'TARGETHUB_DD_KEY' is not set on the server"


@pytest.mark.parametrize(
    "bad",
    [
        {"base_url": "ftp://x"},
        {"hub_mac": "nope"},
        {"node_id": "x"},
        {"node_id": 0},
        {"base_url": "http://user:secret@dd:5003"},
        {"api_key": "inline-secret"},
        {"api_key_env": "lower-case"},
        {"tls_skip_verify": "false"},
        {"allow_insecure_http": "false"},
        {"cycle_delay_seconds": True},
    ],
)
def test_config_validation(bad):
    cfg = {"driver": "dd", "base_url": "http://dd:5003", "hub_mac": MAC, "node_id": 1, "endpoint": 2, **bad}
    with pytest.raises(ValueError):
        build_dd_config(cfg)


def test_config_requires_explicit_opt_in_for_http_api_key():
    cfg = {
        "driver": "dd",
        "base_url": "http://dd:5003",
        "hub_mac": MAC,
        "node_id": 1,
        "endpoint": 2,
        "api_key_env": "TARGETHUB_DD_KEY",
    }
    with pytest.raises(ValueError, match="allow_insecure_http"):
        build_dd_config(cfg)


@pytest.mark.parametrize("hub_mac", ["441D64C0B6B4", "44:1D:64:C0:B6:B4", "44-1D-64-C0-B6-B4"])
def test_config_normalizes_hub_mac_for_dd_api(hub_mac):
    config = build_dd_config(
        {
            "driver": "dd",
            "base_url": "http://10.91.123.139:5001",
            "hub_mac": hub_mac,
            "node_id": 1,
            "endpoint": 6,
            "allow_insecure_http": True,
        }
    )

    assert config.hub_mac == "441D64C0B6B4"


def test_server_only_lab_without_agents(dd, api_key, tmp_path, monkeypatch):
    """A team with no Agents: reservations + DD power from the TargetHub server."""
    state, url = dd
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        alice = create_user(client, admin, "alice")
        target = client.post(
            "/api/v1/targets",
            json={
                "name": "BOARD-DD",
                "capabilities": [
                    {
                        "name": "Power",
                        "capability_type": "power",
                        "provider_config": {
                            "driver": "dd", "base_url": url, "hub_mac": MAC, "node_id": 1, "endpoint": 3,
                            "api_key_env": "TARGETHUB_DD_KEY", "cycle_delay_seconds": 0.5,
                            "confirm_timeout_seconds": 3, "poll_interval_seconds": 0.05,
                            "allow_insecure_http": True,
                        },
                    }
                ],
            },
            headers=auth(admin),
        )
        assert target.status_code == 201, target.text
        capability = client.get(f"/api/v1/targets/{target.json()['id']}", headers=auth(alice)).json()["capabilities"][0]
        assert capability["hosting"] == "server" and capability["mode"] == "dd"
        assert "provider_config" not in capability

        reservation = reserve(client, alice, target.json()["id"])
        session = open_session(client, alice, reservation["id"], "power")
        result = client.post(f"/api/v1/sessions/{session['id']}/execute", json={"operation": "cycle"}, headers=auth(alice))
        assert result.status_code == 200, result.text
        assert result.json()["data"]["power"] == "on"
        assert [cmd["state"] for cmd in state.commands] == ["OFF", "ON"]
        assert "dd-secret" not in result.text

        state.emergency = True
        locked = client.post(f"/api/v1/sessions/{session['id']}/execute", json={"operation": "off"}, headers=auth(alice))
        assert locked.status_code == 409 and "emergency lock" in locked.json()["detail"]


def test_simulated_power_is_refused_in_production(tmp_path, monkeypatch):
    with api_client(tmp_path, monkeypatch) as (client, _db):
        admin = bootstrap(client)
        monkeypatch.setattr(settings, "allow_simulated_providers", False)
        for config in ({}, {"driver": "simulated"}, {"mode": "simulated"}):
            response = client.post(
                "/api/v1/targets",
                json={"name": f"B-{len(config)}-{list(config)}", "capabilities": [
                    {"name": "Power", "capability_type": "power", "provider_config": config}]},
                headers=auth(admin),
            )
            assert response.status_code == 409, (config, response.text)
        monkeypatch.setattr(settings, "allow_simulated_providers", True)
        ok = client.post(
            "/api/v1/targets",
            json={"name": "DEMO", "capabilities": [
                {"name": "Power", "capability_type": "power", "provider_config": {"driver": "simulated"}}]},
            headers=auth(admin),
        )
        assert ok.status_code == 201 and ok.json()["capabilities"][0]["mode"] == "simulated"


def test_agent_dd_backend(dd, monkeypatch):
    """Agent fallback when only the Agent host can reach the DD server."""
    _state, url = dd
    monkeypatch.setenv("TARGETHUB_DD_KEY", "dd-secret")
    agent = _agent_module()
    metadata = {"backend": "dd", "base_url": url, "hub_mac": MAC, "node_id": 2, "endpoint": 1,
                "api_key_env": "TARGETHUB_DD_KEY", "confirm_timeout_seconds": 3,
                "cycle_delay_seconds": 0.5, "poll_interval_seconds": 0.05,
                "allow_insecure_http": True}
    power = agent.PowerRuntime()
    assert power.execute("on", metadata)["data"]["confirmed"] is True
    assert power.execute("status", metadata)["data"]["state"] == "on"
    assert power.execute("cycle", metadata)["success"]


def test_agent_dd_rejects_inline_or_missing_key(monkeypatch):
    agent = _agent_module()
    metadata = {
        "backend": "dd",
        "base_url": "http://127.0.0.1:5003",
        "hub_mac": MAC,
        "node_id": 1,
        "endpoint": 1,
    }
    power = agent.PowerRuntime()

    inline = power.execute("status", {**metadata, "api_key": "secret"})
    assert not inline["success"] and "use 'api_key_env'" in inline["message"]

    monkeypatch.delenv("TARGETHUB_DD_KEY", raising=False)
    missing = power.execute("status", {**metadata, "api_key_env": "TARGETHUB_DD_KEY"})
    assert not missing["success"] and "not set on the Agent" in missing["message"]


def test_agent_dd_cycle_stops_when_off_is_unconfirmed(dd, monkeypatch):
    state, url = dd
    state.disconnected.add(2)
    state.nodes[2]["is_connected"] = False
    state.endpoints[(2, 1)]["current_state"] = "ON"
    monkeypatch.setenv("TARGETHUB_DD_KEY", "dd-secret")
    agent = _agent_module()
    metadata = {
        "backend": "dd",
        "base_url": url,
        "hub_mac": MAC,
        "node_id": 2,
        "endpoint": 1,
        "api_key_env": "TARGETHUB_DD_KEY",
        "confirm_timeout_seconds": 0.1,
        "poll_interval_seconds": 0.05,
        "allow_insecure_http": True,
    }

    result = agent.PowerRuntime().execute("reset", metadata)

    assert not result["success"] and "OFF was not confirmed" in result["message"]
    assert [command["state"] for command in state.commands] == ["OFF"]


def test_agent_dd_maps_malformed_and_poll_failures(monkeypatch):
    agent = _agent_module()
    metadata = {
        "base_url": "http://127.0.0.1:5003",
        "hub_mac": MAC,
        "node_id": 1,
        "endpoint": 1,
        "confirm_timeout_seconds": 0,
    }
    client = agent.DDPowerClient(metadata)
    monkeypatch.setattr(client, "_call", lambda *_args, **_kwargs: (200, {"endpoint": {}}))
    assert "malformed response" in client.status()["message"]

    def call(method, *_args, **_kwargs):
        if method == "POST":
            return 202, {}
        raise urllib.error.URLError("poll failed")

    monkeypatch.setattr(client, "_call", call)
    result = client.set_state(True)
    assert result["success"] and result["data"]["confirmed"] is False
    assert "confirmation failed" in result["message"]
    assert result["data"]["confirmation_error"] == "DD server is unreachable: poll failed"


def test_redirects_are_not_followed_with_api_key(dd, api_key):
    _state, url = dd
    seen = []

    class Recorder(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.headers.get("X-API-Key"))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"endpoint": {"current_state": "ON"}, "node": {}}).encode())

        def log_message(self, _fmt, *_args):
            pass

    destination = ThreadingHTTPServer(("127.0.0.1", 0), Recorder)
    destination_thread = threading.Thread(target=destination.serve_forever, daemon=True)
    destination_thread.start()

    class Redirector(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header(
                "Location",
                f"http://127.0.0.1:{destination.server_port}/capture",
            )
            self.end_headers()

        def log_message(self, _fmt, *_args):
            pass

    redirector = ThreadingHTTPServer(("127.0.0.1", 0), Redirector)
    redirect_thread = threading.Thread(target=redirector.serve_forever, daemon=True)
    redirect_thread.start()
    try:
        result = _provider(f"http://127.0.0.1:{redirector.server_port}").execute("status")
        assert not result.success
        assert "redirect" in result.message

        agent = _agent_module()
        agent_result = agent.PowerRuntime().execute(
            "status",
            {
                "backend": "dd",
                "base_url": f"http://127.0.0.1:{redirector.server_port}",
                "hub_mac": MAC,
                "node_id": 1,
                "endpoint": 2,
                "api_key_env": "TARGETHUB_DD_KEY",
                "allow_insecure_http": True,
            },
        )
        assert not agent_result["success"]
        assert "redirect" in agent_result["message"]
        assert seen == []
    finally:
        redirector.shutdown()
        destination.shutdown()


def test_mock_controls_require_configured_api_key(dd):
    _state, url = dd
    request = urllib.request.Request(f"{url}/_mock/state")
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=2)
    assert error.value.code == 401

    request = urllib.request.Request(
        f"{url}/_mock/state",
        headers={"X-API-Key": "dd-secret"},
    )
    with urllib.request.urlopen(request, timeout=2) as response:
        assert response.status == 200
