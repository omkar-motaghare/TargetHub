import io
import json

import httpx
import pytest

from targethub_sdk import cli
from targethub_sdk.client import TargetHubClient


def factory(handler):
    return lambda url, token, verify=True: TargetHubClient(
        url, token, verify=verify, transport=httpx.MockTransport(handler)
    )


@pytest.fixture(autouse=True)
def isolated_token(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "TOKEN_FILE", tmp_path / "cfg" / "token")
    monkeypatch.delenv("TARGETHUB_TOKEN", raising=False)


def test_login_stores_a_long_lived_api_token_with_private_permissions(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("s3cret\n"))

    def handler(request):
        if request.url.path.endswith("/auth/token"):
            return httpx.Response(200, json={"access_token": "jwt-1", "refresh_token": "thr_1"})
        assert request.headers["authorization"] == "Bearer jwt-1"
        return httpx.Response(201, json={"id": "k1", "token": "thp_secret", "prefix": "thp_secret"[:12]})

    code = cli.main(["login", "--username", "alice", "--password-stdin"], factory(handler))

    assert code == 0
    assert cli.TOKEN_FILE.read_text() == "thp_secret"
    assert oct(cli.TOKEN_FILE.stat().st_mode & 0o777) == "0o600"
    assert "logged in as alice" in capsys.readouterr().out


def test_targets_prints_json_using_stored_token(capsys):
    cli.save_token("stored")
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json=[{"id": "t1", "name": "BOARD"}])

    assert cli.main(["targets"], factory(handler)) == 0
    assert seen["auth"] == "Bearer stored"
    assert json.loads(capsys.readouterr().out) == [{"id": "t1", "name": "BOARD"}]


def test_power_rejects_unknown_operation(capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["power", "s1", "explode"], factory(lambda request: httpx.Response(200, json={})))
    assert caught.value.code == 2


def test_api_errors_exit_nonzero_with_message(capsys):
    def handler(_request):
        return httpx.Response(409, json={"detail": "Target already reserved"})

    assert cli.main(["power", "s1", "on"], factory(handler)) == 1
    assert "Target already reserved" in capsys.readouterr().err


def test_release_by_target_name_finds_your_reservation(capsys):
    def handler(request):
        if request.url.path == "/api/v1/reservations":
            return httpx.Response(200, json=[{"id": "r7", "target_id": "t1", "user_id": "me"}])
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json=[{"id": "t1", "name": "BOARD-1"}])
        assert request.url.path == "/api/v1/reservations/r7/release"
        return httpx.Response(200, json={"id": "r7", "status": "released"})

    assert cli.main(["release", "BOARD-1"], factory(handler)) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "released"


def test_reserve_wait_joins_waitlist_when_busy(capsys, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda _s: None)
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/api/v1/targets":
            return httpx.Response(200, json=[{"id": "t2", "name": "nucleo"}])
        if request.url.path == "/api/v1/reservations" and request.method == "POST":
            return httpx.Response(409, json={"detail": "Target is busy for that window"})
        if request.url.path == "/api/v1/waitlist":
            return httpx.Response(201, json={"id": "w1", "status": "waiting", "reservation_id": None})
        if request.url.path == "/api/v1/waitlist/w1":
            return httpx.Response(200, json={"id": "w1", "status": "fulfilled", "reservation_id": "r5"})
        if request.url.path == "/api/v1/reservations":
            return httpx.Response(200, json=[{"id": "r5", "target_id": "t2"}])
        raise AssertionError(request.url.path)

    assert cli.main(["reserve", "nucleo", "--minutes", "20", "--wait"], factory(handler)) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "r5"
    assert ("POST", "/api/v1/waitlist") in calls


def test_audit_forwards_filters(capsys):
    seen = {}

    def handler(request):
        seen.update(dict(request.url.params))
        return httpx.Response(200, json=[])

    assert cli.main(["audit", "--action", "session.open", "--limit", "5"], factory(handler)) == 0
    assert seen == {"action": "session.open", "limit": "5"}


def test_tunnel_relay_copies_bytes_both_ways():
    import json as _json
    import queue
    import socket as _socket

    from targethub_sdk.cli import relay

    class FakeWs:
        def __init__(self):
            self.incoming: queue.Queue = queue.Queue()
            self.sent: list[bytes] = []

        def recv(self, timeout=None):
            try:
                return self.incoming.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError from None

        def send(self, data):
            self.sent.append(data)

        def close(self):
            pass

    ws = FakeWs()
    local, remote = _socket.socketpair()
    logged: list[str] = []
    ws.incoming.put(b"banner")
    ws.incoming.put(_json.dumps({"type": "notice", "message": "dropped 3 bytes"}))
    thread = __import__("threading").Thread(
        target=relay, args=(ws, lambda: local.recv(1024), local.sendall, logged.append)
    )
    thread.start()
    assert remote.recv(1024) == b"banner"
    remote.sendall(b"hello")
    for _ in range(50):
        if ws.sent:
            break
        __import__("time").sleep(0.05)
    assert ws.sent == [b"hello"]
    ws.incoming.put(_json.dumps({"type": "closed", "reason": "bye"}))
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert any("dropped 3 bytes" in line for line in logged) and any("bye" in line for line in logged)
    local.close()
    remote.close()


def test_logout_revokes_tracked_token_and_clears_both_files(capsys):
    cli.save_token("thp_secret", "token-record")
    revoked = []

    def handler(request):
        revoked.append(request.url.path)
        return httpx.Response(204)

    assert cli.main(["logout"], factory(handler)) == 0
    assert revoked == ["/api/v1/auth/api-tokens/token-record"]
    assert not cli.TOKEN_FILE.exists()
    assert not cli.TOKEN_FILE.with_name("token-id").exists()
    assert "local credentials cleared" in capsys.readouterr().out


def test_logout_clears_local_token_when_revocation_fails(capsys):
    cli.save_token("thp_secret", "token-record")

    def handler(_request):
        return httpx.Response(500, json={"detail": "offline"})

    assert cli.main(["logout"], factory(handler)) == 1
    assert not cli.TOKEN_FILE.exists()
    assert not cli.TOKEN_FILE.with_name("token-id").exists()
    assert "offline" in capsys.readouterr().err


def test_notifications_and_health_commands(capsys):
    seen = []

    def handler(request):
        seen.append((request.method, request.url.path, dict(request.url.params)))
        if request.url.path.endswith("/targets"):
            return httpx.Response(200, json=[{"id": "t1", "name": "BOARD"}])
        if request.url.path.endswith("/results"):
            return httpx.Response(200, json=[])
        return httpx.Response(200, json={"updated": 2})

    assert cli.main(["notifications", "--read"], factory(handler)) == 0
    assert cli.main(["health", "BOARD", "--results", "--limit", "3"], factory(handler)) == 0
    assert ("POST", "/api/v1/notifications/read", {}) in seen
    assert ("GET", "/api/v1/targets/t1/health-check/results", {"limit": "3"}) in seen


def test_overview_command_json_and_csv(capsys):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path.endswith("/overview.csv"):
            return httpx.Response(200, text="targets_total\n1\n")
        return httpx.Response(200, json={"targets": {"total": 1}, "issues": []})

    assert cli.main(["overview"], factory(handler)) == 0
    assert json.loads(capsys.readouterr().out)["targets"]["total"] == 1

    assert cli.main(["overview", "--csv"], factory(handler)) == 0
    assert capsys.readouterr().out == "targets_total\n1\n"
    assert calls == [
        ("GET", "/api/v1/system/overview"),
        ("GET", "/api/v1/system/overview.csv"),
    ]


def test_issues_command(capsys):
    seen = {}

    def handler(request):
        if request.url.path.endswith("/system/issues"):
            seen.update(dict(request.url.params))
            return httpx.Response(200, json={"items": [], "total": 0, "offset": 2, "limit": 5})
        return httpx.Response(200, json={})

    assert cli.main(["issues", "--severity", "error", "--offset", "2", "--limit", "5"], factory(handler)) == 0
    assert seen == {"severity": "error", "offset": "2", "limit": "5"}
    payload = json.loads(capsys.readouterr().out)
    assert payload["offset"] == 2 and payload["limit"] == 5


def test_files_open_with_password_stdin(capsys, monkeypatch):
    monkeypatch.setattr("sys.stdin", io.StringIO("secret\n"))
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, request.content))
        return httpx.Response(200, json={"connected": True})

    assert cli.main(["files", "open", "s1", "--username", "alice", "--password-stdin"], factory(handler)) == 0
    payload = json.loads(calls[0][2])
    assert calls[0][:2] == ("POST", "/api/v1/sessions/s1/files/open")
    assert payload == {"username": "alice", "password": "secret"}
    assert json.loads(capsys.readouterr().out)["connected"] is True


def test_files_list_upload_download_and_close(tmp_path, capsys):
    source = tmp_path / "source.bin"
    source.write_bytes(b"abc")
    destination = tmp_path / "nested" / "download.bin"
    statuses = iter(
        [
            {"transfer_id": "u1", "status": "receiving"},
            {"transfer_id": "u1", "status": "completed"},
            {"transfer_id": "d1", "status": "ready"},
        ]
    )
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path, dict(request.url.params), request.content))
        if request.url.path.endswith("/files") and request.method == "GET":
            return httpx.Response(200, json={"path": "/", "entries": [], "truncated": False})
        if request.url.path.endswith("/files/upload"):
            return httpx.Response(202, json={"transfer_id": "u1", "status": "pending"})
        if request.url.path.endswith("/upload-content"):
            return httpx.Response(202, json={"transfer_id": "u1", "status": "staged"})
        if request.url.path.endswith("/files/download"):
            return httpx.Response(202, json={"transfer_id": "d1", "status": "pending"})
        if request.url.path.endswith("/content"):
            return httpx.Response(200, content=b"hello")
        if request.url.path.endswith("/files/close"):
            return httpx.Response(200, json={"connected": False})
        if "/files/transfers/" in request.url.path and request.method == "GET":
            return httpx.Response(200, json=next(statuses))
        raise AssertionError(request.url.path)

    assert cli.main(["files", "list", "s1", "--path", "/"], factory(handler)) == 0
    assert json.loads(capsys.readouterr().out)["path"] == "/"

    assert cli.main(["files", "upload", "s1", str(source), "/fw.bin", "--timeout", "2"], factory(handler)) == 0
    upload_result = json.loads(capsys.readouterr().out)
    assert upload_result["status"] == "completed"
    upload_content = next(item for item in calls if item[1].endswith("/upload-content"))
    assert upload_content[3] == b"abc"
    assert upload_content[2] == {}

    assert cli.main(["files", "download", "s1", "/fw.bin", str(destination), "--timeout", "2"], factory(handler)) == 0
    download_result = json.loads(capsys.readouterr().out)
    assert download_result["status"] == "completed"
    assert destination.read_bytes() == b"hello"

    assert cli.main(["files", "close", "s1"], factory(handler)) == 0
    assert json.loads(capsys.readouterr().out) == {"connected": False}
