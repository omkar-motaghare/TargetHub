"""Agent behaviour that must hold on every supported host OS (Linux, Raspberry Pi, Windows).

No pty, termios or GPIO: these tests also run on the Windows CI runner.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import threading
from functools import partial
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

AGENT = Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"


@pytest.fixture(scope="module")
def agent():
    spec = importlib.util.spec_from_file_location("targethub_agent_portable", AGENT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        return None


@pytest.fixture
def artifact_server(tmp_path):
    (tmp_path / "fw.bin").write_bytes(b"firmware-v1")
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(tmp_path)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/fw.bin", hashlib.sha256(b"firmware-v1").hexdigest()
    server.shutdown()
    server.server_close()


def test_platform_is_supported(agent):
    agent.ensure_supported_platform()


def test_simulated_board_console_through_router(agent):
    router = agent.OperationRouter({"resources": []})
    base = {"session_id": "s1", "resource_id": "r1", "resource_key": "sim://board", "resource_type": "serial",
            "resource_metadata": {"simulated": True}}
    assert router.execute({**base, "operation": "open", "params": {}})["success"]
    assert router.execute({**base, "operation": "write", "params": {"text": "hello\n"}})["success"]
    read = router.execute({**base, "operation": "read", "params": {"size": 4096, "wait_ms": 1000}})
    assert read["success"] and "hello" in read["data"]["data_text"]
    assert router.execute({**base, "operation": "close", "params": {}})["success"]


def test_unknown_serial_path_is_refused(agent):
    router = agent.OperationRouter({"resources": []})
    result = router.execute({"session_id": "s1", "resource_id": "r1", "resource_key": "COM99",
                             "resource_type": "serial", "operation": "open", "params": {}})
    assert result["success"] is False


def test_power_is_unsupported_and_deploy_needs_local_configuration(agent):
    router = agent.OperationRouter({"resources": []})
    power = router.execute({"resource_key": "power:x", "resource_type": "power", "operation": "status"})
    assert power == {"success": False, "message": "Unsupported resource type 'power'"}
    deploy = router.execute({"resource_key": "deploy:x", "resource_type": "deploy", "operation": "status"})
    assert deploy == {"success": False, "message": "Resource is not configured on this Agent"}


def test_deploy_runs_configured_command_after_checksum(agent, artifact_server, tmp_path):
    url, sha = artifact_server
    target = tmp_path / "flashed.bin"
    copy = f"import shutil,sys; shutil.copy(sys.argv[1], {str(target)!r})"
    config = {"resources": [{"resource_key": "deploy:flash", "resource_type": "deploy",
                             "metadata": {"command": [sys.executable, "-c", copy, "{artifact}"], "allow_http": True}}]}
    router = agent.OperationRouter(config)
    payload = {"resource_key": "deploy:flash", "resource_type": "deploy", "operation": "deploy"}

    bad = router.execute({**payload, "params": {"url": url, "sha256": "0" * 64}})
    assert bad["success"] is False and "mismatch" in bad["message"] and not target.exists()

    ok = router.execute({**payload, "params": {"url": url, "sha256": sha}})
    assert ok["success"], ok
    assert target.read_bytes() == b"firmware-v1"


def test_config_round_trip(agent, tmp_path):
    path = tmp_path / "nested" / "agent.json"
    agent.save_config(path, {"targethub_url": "https://hub.example", "resources": []})
    assert json.loads(path.read_text())["targethub_url"] == "https://hub.example"
    assert agent.load_config(path)["targethub_url"] == "https://hub.example"


def test_load_config_accepts_windows_powershell_utf8_bom(agent, tmp_path):
    path = tmp_path / "agent.json"
    path.write_bytes(
        b"\xef\xbb\xbf"
        + json.dumps({"targethub_url": "http://hub:5051", "enrollment_token": "token"}).encode("utf-8")
    )

    assert agent.load_config(path)["targethub_url"] == "http://hub:5051"


def test_hub_api_requests_bypass_system_proxy(agent, monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.server.received_path = self.path
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok": true}')

        def log_message(self, *args):
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    try:
        result = agent.api_request(
            f"http://127.0.0.1:{server.server_port}/api/v1/agents/enroll",
            {"token": "test"},
        )
        assert result == {"ok": True}
        assert server.received_path == "/api/v1/agents/enroll"
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_enroll_only_mode_exits_after_saving_credential(agent, tmp_path, monkeypatch):
    config_path = tmp_path / "agent.json"
    config = {"targethub_url": "http://hub:5051", "enrollment_token": "token", "allow_insecure_http": True}
    agent.save_config(config_path, config)

    def fake_enroll(current, path, request_timeout):
        current["agent_id"] = "agent-1"
        current["credential"] = "credential"
        current.pop("enrollment_token", None)
        agent.save_config(path, current)

    monkeypatch.setattr(agent, "enroll", fake_enroll)
    monkeypatch.setattr(
        sys,
        "argv",
        ["targethub-agent", "--config", str(config_path), "--enroll-only"],
    )

    assert agent.main() == 0
    saved = agent.load_config(config_path)
    assert saved["agent_id"] == "agent-1"
    assert "enrollment_token" not in saved
