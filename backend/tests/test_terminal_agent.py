from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import socket
import threading
from pathlib import Path

import paramiko
import pytest

from app.services.agent_config_service import derive_config_signing_key
from app.services.terminal_auth_service import TerminalAuthService

AGENT_PATH = (
    Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"
)


@pytest.fixture(scope="module")
def agent_module():
    spec = importlib.util.spec_from_file_location("targethub_terminal_runtime", AGENT_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TelnetFixture:
    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(2)
        self.port = self.sock.getsockname()[1]
        self.connection = None
        self.received = bytearray()
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        self.connection, _ = self.sock.accept()
        self.connection.sendall(
            b"login: \xff\xfd\x18\xff\xfd\x1f"
        )
        while True:
            try:
                data = self.connection.recv(4096)
                if not data:
                    return
                self.received.extend(data)
                echo = data
                for reply in (b"\xff\xfb\x18", b"\xff\xfb\x1f"):
                    echo = echo.replace(reply, b"")
                while True:
                    suboption = echo.find(b"\xff\xfa\x1f")
                    end = echo.find(b"\xff\xf0", suboption + 3) if suboption >= 0 else -1
                    if suboption < 0 or end < 0:
                        break
                    echo = echo[:suboption] + echo[end + 2 :]
                if echo:
                    self.connection.sendall(echo)
            except OSError:
                return

    def close(self):
        if self.connection is not None:
            self.connection.close()
        self.sock.close()


class SSHServerInterface(paramiko.ServerInterface):
    def __init__(self, public_key, allow_none_auth: bool = False):
        self.public_key = public_key
        self.allow_none_auth = allow_none_auth
        self.event = threading.Event()
        self.resize = None
        self.prompt_mode = False
        self.seen_password_lines: list[str] = []

    def check_auth_password(self, username, password):
        return (
            paramiko.AUTH_SUCCESSFUL
            if username == "root" and password == "terminal-password"
            else paramiko.AUTH_FAILED
        )

    def check_auth_publickey(self, username, key):
        return (
            paramiko.AUTH_SUCCESSFUL
            if username == "key-user" and key.asbytes() == self.public_key.asbytes()
            else paramiko.AUTH_FAILED
        )

    def check_auth_none(self, username):
        if self.allow_none_auth and username == "root":
            self.prompt_mode = True
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED if kind == "session" else paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_pty_request(
        self, channel, term, width, height, pixelwidth, pixelheight, modes
    ):
        self.resize = (term, width, height)
        return True

    def check_channel_window_change_request(
        self, channel, width, height, pixelwidth, pixelheight
    ):
        self.resize = ("xterm-256color", width, height)
        return True

    def check_channel_shell_request(self, channel):
        self.event.set()
        return True


class SSHFixture:
    def __init__(self, public_key, *, allow_none_auth: bool = False):
        self.host_key = paramiko.RSAKey.generate(1024)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(2)
        self.port = self.sock.getsockname()[1]
        self.server = SSHServerInterface(public_key, allow_none_auth=allow_none_auth)
        self.transports = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            transport = paramiko.Transport(conn)
            self.transports.append(transport)
            try:
                transport.add_server_key(self.host_key)
                transport.start_server(server=self.server)
                channel = transport.accept(5)
                if channel is None:
                    continue
                if self.server.prompt_mode:
                    channel.send(b"login password: ")
                else:
                    channel.send(b"ssh-ready ")
                while True:
                    data = channel.recv(4096)
                    if not data:
                        break
                    if self.server.prompt_mode:
                        line = data.decode("utf-8", errors="replace").strip()
                        self.server.seen_password_lines.append(line)
                        if line == "terminal-password":
                            channel.sendall(b"\r\nssh-ready ")
                            self.server.prompt_mode = False
                        else:
                            channel.sendall(b"\r\nlogin failed\r\npassword: ")
                        continue
                    channel.sendall(data.upper())
            except (OSError, EOFError):
                transport.close()

    @property
    def fingerprint(self):
        return "SHA256:" + base64.urlsafe_b64encode(
            hashlib.sha256(self.host_key.asbytes()).digest()
        ).rstrip(b"=").decode()

    def close(self):
        for transport in self.transports:
            transport.close()
        self.sock.close()


def _telnet_config(port: int) -> dict:
    return {
        "resources": [
            {
                "resource_key": "tunnel:console",
                "resource_type": "tunnel",
                "display_name": "Console",
                "metadata": {
                    "host": "127.0.0.1",
                    "port": port,
                    "protocol": "telnet",
                },
            }
        ]
    }


def _op(operation: str, session_id: str = "session-1", **params):
    if operation in {"open", "read", "write", "resize", "close"}:
        params.setdefault("generation", 1)
    return {
        "session_id": session_id,
        "resource_id": "resource-1",
        "resource_key": "tunnel:console",
        "resource_type": "tunnel",
        "operation": operation,
        "params": {"transport": "terminal", **params},
    }


def _read(router, expected: int, session_id: str = "session-1") -> bytes:
    result = b""
    for _ in range(40):
        response = router.execute(
            _op("read", session_id=session_id, size=65536, wait_ms=100)
        )
        result += base64.b64decode(response["data"]["data_b64"])
        if len(result) >= expected:
            return result
    return result


def test_telnet_runtime_negotiates_and_round_trips_bytes(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        opened = router.execute(
            _op(
                "open",
                protocol="telnet",
                cols=100,
                rows=32,
            )
        )
        assert opened["success"]
        assert _read(router, 7) == b"login: "
        written = router.execute(
            _op("write", data_b64=base64.b64encode(b"\xffhello").decode())
        )
        assert written["success"]
        assert b"\xffhello" in _read(router, 6)
        assert router.execute(_op("resize", cols=120, rows=40))["success"]
        for _ in range(40):
            if b"\xff\xfa\x1f" in fixture.received:
                break
            threading.Event().wait(0.05)
        assert b"\xff\xfb\x18" in fixture.received
        assert b"\xff\xfb\x1f" in fixture.received
        assert b"\xff\xfa\x1f" in fixture.received
    finally:
        router.terminal.close_all()
        fixture.close()


def test_telnet_negotiation_and_payload_writes_are_serialized(agent_module, monkeypatch):
    channel = object.__new__(agent_module.TelnetChannel)
    channel._write_lock = threading.Lock()
    channel._iac_buffer = bytearray()
    channel._negotiated_options = set()
    channel._closed = threading.Event()
    channel._cond = threading.Condition()
    channel._buffer = bytearray()
    channel.dropped = 0
    channel.eof = False
    lock_owner: list[str] = []

    class CheckedSocket:
        def recv(self, _size):
            channel._closed.set()
            return bytes((agent_module.TelnetChannel.IAC, agent_module.TelnetChannel.DO, 24))

        def sendall(self, _data):
            assert not channel._write_lock.acquire(blocking=False)
            lock_owner.append("writer")

    channel.port = CheckedSocket()
    monkeypatch.setattr(channel, "_append_terminal", lambda _data: None)

    channel._read_loop()

    assert lock_owner == ["writer"]


def test_terminal_runtime_rejects_stale_owner_and_missing_pin(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        assert router.execute(
            _op("open", protocol="telnet", cols=80, rows=24)
        )["success"]
        stale = _op("write", data_b64=base64.b64encode(b"x").decode())
        stale["session_id"] = "old-session"
        assert not router.execute(stale)["success"]
        resumed = router.execute(
            _op("open", protocol="telnet", cols=90, rows=30, resume=True)
        )
        assert resumed["success"] and resumed["data"]["resumed"]
    finally:
        router.terminal.close_all()
        fixture.close()

    ssh_router = agent_module.OperationRouter(
        {
            "resources": [
                {
                    "resource_key": "tunnel:console",
                    "resource_type": "tunnel",
                    "display_name": "SSH",
                    "metadata": {"host": "127.0.0.1", "port": 22, "protocol": "ssh"},
                }
            ]
        }
    )
    result = ssh_router.execute(
        _op("open", protocol="ssh", cols=80, rows=24)
    )
    assert not result["success"]
    assert result["message"] == "SSH host key mismatch"


def test_terminal_grace_close_allows_resume_then_closes(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    router.terminal.idle_timeout = 10
    try:
        assert router.execute(
            _op("open", protocol="telnet", cols=80, rows=24)
        )["success"]
        assert router.execute(
            _op("close", grace_seconds=1)
        )["success"]
        resumed = router.execute(
            _op(
                "open",
                protocol="telnet",
                cols=80,
                rows=24,
                resume=True,
                generation=2,
            )
        )
        assert resumed["success"] and resumed["data"]["resumed"]
        assert router.execute(
            _op("close", grace_seconds=1, generation=2)
        )["success"]
        threading.Event().wait(1.1)
        assert not router.terminal._channels
    finally:
        router.terminal.close_all()
        fixture.close()


def test_terminal_ignores_close_from_previous_connection_generation(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        assert router.execute(
            _op("open", protocol="telnet", cols=80, rows=24, generation=1)
        )["success"]
        channel = router.terminal._channels["resource-1"]
        resumed = router.execute(
            _op(
                "open",
                protocol="telnet",
                cols=80,
                rows=24,
                resume=True,
                generation=2,
            )
        )

        assert resumed["success"] and resumed["data"]["resumed"]
        regressed = router.execute(
            _op(
                "open",
                protocol="telnet",
                cols=80,
                rows=24,
                resume=True,
                generation=1,
            )
        )
        assert not regressed["success"]
        assert "stale" in regressed["message"].lower()
        stale = router.execute(_op("close", generation=1))
        assert stale["success"] and "ignored" in stale["message"]
        assert router.terminal._channels["resource-1"] is channel
        assert channel.generation == 2
    finally:
        router.terminal.close_all()
        fixture.close()


def test_terminal_stale_io_does_not_cancel_current_grace_close(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        assert router.execute(
            _op("open", protocol="telnet", cols=80, rows=24, generation=2)
        )["success"]
        assert router.execute(
            _op("close", grace_seconds=1, generation=2)
        )["success"]
        for operation, extra in (
            ("read", {"size": 1, "wait_ms": 0}),
            ("write", {"data_b64": base64.b64encode(b"x").decode()}),
            ("resize", {"cols": 80, "rows": 24}),
        ):
            result = router.execute(
                _op(operation, generation=1, **extra)
            )
            assert not result["success"]
            assert "stale" in result["message"].lower()

        stale_resume = router.execute(
            _op(
                "open",
                protocol="telnet",
                cols=80,
                rows=24,
                resume=True,
                generation=1,
            )
        )
        assert not stale_resume["success"]
        threading.Event().wait(1.1)
        assert not router.terminal._channels
    finally:
        router.terminal.close_all()
        fixture.close()


@pytest.mark.parametrize("operation", ["write", "read", "resize"])
def test_terminal_io_generation_check_and_execution_are_atomic(
    agent_module, monkeypatch, operation
):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        assert router.execute(
            _op("open", protocol="telnet", cols=80, rows=24, generation=1)
        )["success"]
        channel = router.terminal._channels["resource-1"]
        started = threading.Event()
        release = threading.Event()
        execution_done = threading.Event()
        resume_done = threading.Event()
        original = getattr(channel, operation)
        results = {}

        def delayed(*args, **kwargs):
            started.set()
            assert release.wait(timeout=2)
            return original(*args, **kwargs)

        monkeypatch.setattr(channel, operation, delayed)

        def run_operation():
            params = {
                "write": {
                    "data_b64": base64.b64encode(b"x").decode(),
                },
                "read": {"size": 1, "wait_ms": 0},
                "resize": {"cols": 100, "rows": 30},
            }[operation]
            results[operation] = router.execute(
                _op(operation, generation=1, **params)
            )
            execution_done.set()

        def resume():
            results["resume"] = router.execute(
                _op(
                    "open",
                    protocol="telnet",
                    cols=80,
                    rows=24,
                    resume=True,
                    generation=2,
                )
            )
            resume_done.set()

        writer = threading.Thread(target=run_operation)
        resumer = threading.Thread(target=resume)
        writer.start()
        assert started.wait(timeout=1)
        resumer.start()
        assert not resume_done.wait(timeout=0.1)
        release.set()
        assert execution_done.wait(timeout=2)
        assert resume_done.wait(timeout=2)
        writer.join()
        resumer.join()

        assert results[operation]["success"]
        assert results["resume"]["success"]
        assert channel.generation == 2
    finally:
        router.terminal.close_all()
        fixture.close()


def test_terminal_stale_grace_callback_cannot_close_resumed_channel(agent_module):
    fixture = TelnetFixture()
    router = agent_module.OperationRouter(_telnet_config(fixture.port))
    try:
        assert router.execute(_op("open", protocol="telnet", cols=80, rows=24))["success"]
        previous = router.terminal._channels["resource-1"]
        stale_token = object()
        timer = threading.Timer(60, lambda: None)

        class ReplacementChannel:
            session_id = "session-1"

            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True

        replacement = ReplacementChannel()
        router.terminal._grace_timers["resource-1"] = (
            stale_token,
            timer,
            previous,
        )
        router.terminal._channels["resource-1"] = replacement

        router.terminal._grace_close(
            "resource-1",
            "session-1",
            stale_token,
        )

        assert router.terminal._channels["resource-1"] is replacement
        assert not replacement.closed
        previous.close()
    finally:
        router.terminal.close_all()
        fixture.close()


def test_raw_tunnel_bypasses_terminal_runtime_for_ssh_protocol_metadata(agent_module):
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    port = server.getsockname()[1]
    received = bytearray()

    def serve():
        connection, _ = server.accept()
        with connection:
            received.extend(connection.recv(4096))

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    router = agent_module.OperationRouter(
        {
            "resources": [
                {
                    "resource_key": "tunnel:console",
                    "resource_type": "tunnel",
                    "display_name": "Raw SSH bytes",
                    "metadata": {
                        "host": "127.0.0.1",
                        "port": port,
                        "protocol": "ssh",
                    },
                }
            ]
        }
    )
    payload = b"\x00opaque\xff"
    try:
        raw_open = _op("open")
        raw_open["params"] = {}
        assert router.execute(raw_open)["success"]
        raw_write = _op("write", data_b64=base64.b64encode(payload).decode())
        raw_write["params"].pop("transport")
        assert router.execute(raw_write)["success"]
        thread.join(timeout=2)

        assert received == payload
        assert router.tunnel._channels
        assert not router.terminal._channels
        invalid = _op("open")
        invalid["params"] = {"transport": "unknown"}
        assert not router.execute(invalid)["success"]
        invalid["params"] = {"transport": None}
        assert not router.execute(invalid)["success"]
        invalid["params"] = {"transport": ""}
        assert not router.execute(invalid)["success"]
    finally:
        router.serial.close_all()
        router.tunnel.close_all()
        router.terminal.close_all()
        server.close()


def test_telnet_rejects_unbounded_iac_negotiation(agent_module):
    channel = object.__new__(agent_module.TelnetChannel)
    channel._iac_buffer = bytearray()
    channel._negotiated_options = set()
    channel._iac_buffer.extend(bytes((agent_module.TelnetChannel.IAC, agent_module.TelnetChannel.SB)))
    channel._iac_buffer.extend(b"x" * agent_module.MAX_TELNET_IAC_BUFFER_BYTES)

    with pytest.raises(ValueError, match="bounded buffer"):
        channel._parse(b"")


def test_ssh_runtime_password_key_auth_resize_and_pin(agent_module):
    client_key = paramiko.RSAKey.generate(1024)
    fixture = SSHFixture(client_key)
    config = {
        "agent_id": "agent-ssh",
        "config_signing_key": derive_config_signing_key("agent-ssh"),
    }
    metadata = {
        "host": "127.0.0.1",
        "port": fixture.port,
        "protocol": "ssh",
        "host_key_sha256": fixture.fingerprint,
    }
    router = agent_module.OperationRouter(
        config
        | {
            "resources": [
                {
                    "resource_key": "tunnel:console",
                    "resource_type": "tunnel",
                    "display_name": "SSH",
                    "metadata": metadata,
                }
            ]
        }
    )

    def operation(auth, session="session-ssh", cols=90, rows=28):
        envelope = TerminalAuthService.seal(
            agent_id="agent-ssh",
            session_id=session,
            resource_id="resource-1",
            protocol="ssh",
            auth=auth,
        )
        payload = _op(
            "open",
            protocol="ssh",
            cols=cols,
            rows=rows,
        )
        payload.update(
            {
                "resource_id": "resource-1",
                "session_id": session,
            }
        )
        payload["params"]["auth"] = envelope
        return payload

    try:
        opened = router.execute(
            operation(
                {
                    "username": "root",
                    "method": "password",
                    "password": "terminal-password",
                }
            )
        )
        assert opened["success"]
        assert _read(router, 10, "session-ssh") == b"ssh-ready "
        assert router.execute(
            _op(
                "write",
                session_id="session-ssh",
                data_b64=base64.b64encode(b"secret").decode(),
            )
        )["success"]
        assert b"SECRET" in _read(router, 6, "session-ssh")
        assert router.execute(
            _op("resize", session_id="session-ssh", cols=120, rows=40)
        )["success"]
        for _ in range(40):
            if fixture.server.resize == ("xterm-256color", 120, 40):
                break
            threading.Event().wait(0.05)
        assert fixture.server.resize == ("xterm-256color", 120, 40)
        assert router.execute(_op("close", session_id="session-ssh"))["success"]

        key_buffer = io.StringIO()
        client_key.write_private_key(key_buffer, password="key-passphrase")
        key_open = operation(
            {
                "username": "key-user",
                "method": "private_key",
                "private_key": key_buffer.getvalue(),
                "passphrase": "key-passphrase",
            },
            session="session-key",
        )
        assert router.execute(key_open)["success"]
        router.execute(_op("close", session_id="session-key"))
    finally:
        router.terminal.close_all()
        fixture.close()

    wrong = dict(metadata)
    wrong["host_key_sha256"] = "SHA256:" + "A" * 43
    wrong_router = agent_module.OperationRouter(
        config
        | {
            "resources": [
                {
                    "resource_key": "tunnel:console",
                    "resource_type": "tunnel",
                    "display_name": "SSH",
                    "metadata": wrong,
                }
            ]
        }
    )
    payload = operation(
        {
            "username": "root",
            "method": "password",
            "password": "terminal-password",
        }
    )
    assert wrong_router.execute(payload)["message"] == "SSH host key mismatch"


def test_ssh_prompt_mode_reports_targets_without_auth_none_support(agent_module):
    client_key = paramiko.RSAKey.generate(1024)
    fixture = SSHFixture(client_key, allow_none_auth=False)
    config = {
        "agent_id": "agent-ssh",
        "config_signing_key": derive_config_signing_key("agent-ssh"),
    }
    router = agent_module.OperationRouter(
        config
        | {
            "resources": [
                {
                    "resource_key": "tunnel:console",
                    "resource_type": "tunnel",
                    "display_name": "SSH",
                    "metadata": {
                        "host": "127.0.0.1",
                        "port": fixture.port,
                        "protocol": "ssh",
                        "host_key_sha256": fixture.fingerprint,
                    },
                }
            ]
        }
    )
    try:
        envelope = TerminalAuthService.seal(
            agent_id="agent-ssh",
            session_id="session-1",
            resource_id="resource-1",
            protocol="ssh",
            auth={"username": "root", "method": "prompt"},
        )
        payload = _op(
            "open",
            protocol="ssh",
            cols=80,
            rows=24,
            auth_mode="prompt",
        )
        payload["params"]["auth"] = envelope
        result = router.execute(payload)
        assert result["success"] is False
        assert (
            result["message"]
            == "Target does not allow SSH prompt login; use pre-auth password or key"
        )
    finally:
        router.terminal.close_all()
        fixture.close()
