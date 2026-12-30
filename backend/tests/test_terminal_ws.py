from __future__ import annotations

import importlib.util
import json
import socket
import threading
from pathlib import Path

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.core.exceptions import ConflictResource
from app.models.agent_operation import AgentOperation
from app.services.provider_gateway import ProviderGateway
from tests.helpers import (
    FakeAgent,
    agent_target,
    api_client,
    auth,
    bootstrap,
    create_user,
    enroll_agent,
    heartbeat,
    open_session,
    reserve,
)

AGENT_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"
)


@pytest.fixture(scope="module")
def agent_module():
    spec = importlib.util.spec_from_file_location("targethub_terminal_ws", AGENT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TelnetServer:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        try:
            conn, _ = self.sock.accept()
            with conn:
                conn.sendall(b"welcome> ")
                while True:
                    data = conn.recv(4096)
                    if not data:
                        return
                    conn.sendall(data)
        except OSError:
            return

    def close(self):
        self.sock.close()


def _resource_config(port: int, protocol: str) -> dict:
    metadata = {
        "host": "127.0.0.1",
        "port": port,
        "protocol": protocol,
    }
    if protocol == "ssh":
        metadata["host_key_sha256"] = "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
    return {
        "resources": [
            {
                "resource_key": "tunnel:console",
                "resource_type": "tunnel",
                "display_name": "Console",
                "metadata": metadata,
            }
        ]
    }


def _lab(client, router, port, *, capability_type: str = "telnet", resource_protocol: str = "telnet"):
    admin = bootstrap(client)
    alice = create_user(client, admin, "alice-terminal")
    agent_id, credential = enroll_agent(client, admin)
    ids = heartbeat(
        client,
        agent_id,
        credential,
        [
            {
                "resource_key": "tunnel:console",
                "resource_type": "tunnel",
                "display_name": "Console",
                "metadata": {
                    "host": "127.0.0.1",
                    "port": port,
                    "protocol": resource_protocol,
                    **(
                        {"host_key_sha256": "SHA256:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"}
                        if resource_protocol == "ssh"
                        else {}
                    ),
                },
            }
        ],
    )
    target = agent_target(
        client,
        admin,
        "BOARD-TERMINAL",
        [
            {
                "name": capability_type.upper(),
                "capability_type": capability_type,
                "agent_id": agent_id,
                "resource_id": ids["tunnel:console"],
            }
        ],
    )
    reservation = reserve(client, alice, target["id"])
    session = open_session(client, alice, reservation["id"], capability_type)
    return admin, alice, agent_id, credential, session, reservation, router


def _receive_bytes(ws, size: int) -> bytes:
    data = b""
    for _ in range(40):
        message = ws.receive()
        if message.get("bytes") is not None:
            data += message["bytes"]
        elif message.get("text"):
            decoded = json.loads(message["text"])
            assert decoded["type"] != "closed", decoded
        if len(data) >= size:
            return data
    raise AssertionError("terminal output timed out")


def test_terminal_websocket_authorizes_relays_binary_resizes_and_closes(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            _, alice, agent_id, credential, session, _, router = _lab(
                client, router, server.port
            )
            with FakeAgent(client, agent_id, credential, router.execute) as fake:
                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as ws:
                    ws.send_text(json.dumps({"type": "auth", "token": alice}))
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "connect",
                                "protocol": "telnet",
                                "cols": 100,
                                "rows": 30,
                            }
                        )
                    )
                    ready = json.loads(ws.receive_text())
                    assert ready["type"] == "ready" and ready["protocol"] == "telnet"
                    assert _receive_bytes(ws, 9) == b"welcome> "
                    ws.send_bytes(b"hello")
                    assert _receive_bytes(ws, 5) == b"hello"
                    ws.send_text(json.dumps({"type": "resize", "cols": 120, "rows": 40}))
                    ws.send_text(json.dumps({"type": "close"}))
                    closed = json.loads(ws.receive_text())
                    assert closed["type"] == "closed"
                assert all("hello" not in str(item) for item in fake.seen if item["operation"] == "open")
                assert any(item["operation"] == "resize" for item in fake.seen)
                read_ops = [item for item in fake.seen if item["operation"] == "read"]
                assert read_ops
                assert all(item["params"].get("wait_ms") == 100 for item in read_ops)
    finally:
        router.terminal.close_all()
        server.close()


def test_terminal_websocket_rejects_bad_token_and_other_owner(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            admin, _, _, _, session, _, _ = _lab(client, router, server.port)
            with client.websocket_connect(
                f"/api/v1/sessions/{session['id']}/terminal/ws"
            ) as ws:
                ws.send_text(json.dumps({"type": "auth", "token": "bad"}))
                closed = json.loads(ws.receive_text())
                assert closed["reason"] == "Authentication failed"
                with pytest.raises(WebSocketDisconnect):
                    ws.receive_text()

            bob = create_user(client, admin, "bob-terminal")
            with client.websocket_connect(
                f"/api/v1/sessions/{session['id']}/terminal/ws"
            ) as ws:
                ws.send_text(json.dumps({"type": "auth", "token": bob}))
                response = client.get(
                    f"/api/v1/sessions/{session['id']}",
                    headers=auth(bob),
                )
                assert response.status_code == 403
                closed = json.loads(ws.receive_text())
                assert closed["reason"] == "Session belongs to another user"
    finally:
        router.terminal.close_all()
        server.close()


def test_terminal_websocket_resumes_existing_channel_without_auth(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            _, alice, agent_id, credential, session, _, router = _lab(
                client, router, server.port
            )
            with FakeAgent(client, agent_id, credential, router.execute):
                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as first:
                    first.send_text(json.dumps({"type": "auth", "token": alice}))
                    first.send_text(
                        json.dumps(
                            {
                                "type": "connect",
                                "protocol": "telnet",
                                "cols": 80,
                                "rows": 24,
                            }
                        )
                    )
                    assert json.loads(first.receive_text())["type"] == "ready"
                    assert _receive_bytes(first, 9) == b"welcome> "

                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as second:
                    second.send_text(json.dumps({"type": "auth", "token": alice}))
                    second.send_text(
                        json.dumps({"type": "resume", "cols": 90, "rows": 30})
                    )
                    ready = json.loads(second.receive_text())
                    assert ready["resumed"]
                    second.send_text(json.dumps({"type": "close"}))
                    for _ in range(20):
                        message = second.receive()
                        if message.get("text"):
                            value = json.loads(message["text"])
                            if value["type"] == "closed":
                                break
    finally:
        router.terminal.close_all()
        server.close()


def test_terminal_websocket_queues_fallback_when_explicit_close_fails(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    original = ProviderGateway._terminal_execute_async
    close_calls = []

    async def fail_explicit_close(
        self,
        session_id,
        user_id,
        operation,
        params=None,
        *,
        auth=None,
        detached=False,
    ):
        if operation == "close":
            close_calls.append(detached)
            if not detached:
                raise ConflictResource("forced explicit close failure")
        return await original(
            self,
            session_id,
            user_id,
            operation,
            params,
            auth=auth,
            detached=detached,
        )

    monkeypatch.setattr(ProviderGateway, "_terminal_execute_async", fail_explicit_close)
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            _, alice, agent_id, credential, session, _, router = _lab(
                client, router, server.port
            )
            with FakeAgent(client, agent_id, credential, router.execute):
                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as ws:
                    ws.send_text(json.dumps({"type": "auth", "token": alice}))
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "connect",
                                "protocol": "telnet",
                                "cols": 80,
                                "rows": 24,
                            }
                        )
                    )
                    assert json.loads(ws.receive_text())["type"] == "ready"
                    ws.send_text(json.dumps({"type": "close"}))
                    assert ws.receive()["type"] == "websocket.close"

        assert close_calls == [False, True]
    finally:
        router.terminal.close_all()
        server.close()


def test_terminal_session_cleanup_uses_explicit_terminal_transport(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, db_factory):
            _, alice, _, _, session, _, _ = _lab(client, router, server.port)
            response = client.post(
                f"/api/v1/sessions/{session['id']}/close",
                headers=auth(alice),
            )
            assert response.status_code == 200, response.text
            with db_factory() as db:
                cleanup = db.scalar(
                    select(AgentOperation).where(
                        AgentOperation.session_id == session["id"],
                        AgentOperation.operation == "close",
                    )
                )
                assert cleanup is not None
                assert cleanup.params == {
                    "transport": "terminal",
                    "cleanup": True,
                }
    finally:
        router.terminal.close_all()
        server.close()


def test_generic_execute_and_status_never_expose_terminal_bytes(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "telnet"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            _, alice, agent_id, credential, session, _, router = _lab(
                client, router, server.port
            )
            with FakeAgent(client, agent_id, credential, router.execute) as fake:
                denied = client.post(
                    f"/api/v1/sessions/{session['id']}/execute",
                    json={"operation": "read", "params": {}},
                    headers=auth(alice),
                )
                assert denied.status_code == 409
                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as ws:
                    ws.send_text(json.dumps({"type": "auth", "token": alice}))
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "connect",
                                "protocol": "telnet",
                                "cols": 80,
                                "rows": 24,
                            }
                        )
                    )
                    assert json.loads(ws.receive_text())["type"] == "ready"
                    ws.send_text(json.dumps({"type": "close"}))
                    closed = None
                    for _ in range(20):
                        message = ws.receive()
                        if message.get("text"):
                            value = json.loads(message["text"])
                            if value["type"] == "closed":
                                closed = value
                                break
                    assert closed is not None
                for seen in fake.seen:
                    if seen["operation"] != "close":
                        response = client.get(
                            f"/api/v1/sessions/{session['id']}/operations/{seen['id']}",
                            headers=auth(alice),
                        )
                        assert response.status_code == 200
                        assert response.headers["cache-control"] == "no-store"
                        assert response.json()["data"] == {}
    finally:
        router.terminal.close_all()
        server.close()


def test_terminal_websocket_ssh_prompt_mode_uses_username_without_presealed_password(
    tmp_path, monkeypatch, agent_module
):
    server = TelnetServer()
    router = agent_module.OperationRouter(_resource_config(server.port, "ssh"))
    try:
        with api_client(tmp_path, monkeypatch) as (client, _db):
            _, alice, agent_id, credential, session, _, _ = _lab(
                client,
                router,
                server.port,
                capability_type="ssh",
                resource_protocol="ssh",
            )
            with FakeAgent(client, agent_id, credential, router.execute) as fake:
                with client.websocket_connect(
                    f"/api/v1/sessions/{session['id']}/terminal/ws"
                ) as ws:
                    ws.send_text(json.dumps({"type": "auth", "token": alice}))
                    ws.send_text(
                        json.dumps(
                            {
                                "type": "connect",
                                "protocol": "ssh",
                                "cols": 100,
                                "rows": 30,
                                "auth_mode": "prompt",
                                "username": "root",
                                "auth": {"method": "prompt"},
                            }
                        )
                    )
                    closed = json.loads(ws.receive_text())
                    assert closed["type"] == "closed"
                    assert closed["reason"] in {
                        "Terminal connection failed",
                        "Target does not allow SSH prompt login; use pre-auth password or key",
                        "Terminal setup failed",
                    }

                open_ops = [item for item in fake.seen if item["operation"] == "open"]
                assert open_ops
                assert open_ops[0]["params"]["auth_mode"] == "prompt"
                assert "password" not in json.dumps(open_ops[0])
    finally:
        router.terminal.close_all()
        server.close()
