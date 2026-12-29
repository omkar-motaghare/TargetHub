import hashlib
import importlib.util
import io
import stat
from pathlib import Path

import pytest

RUNTIME_PATH = Path(__file__).resolve().parents[1] / "app" / "web" / "agent" / "targethub_agent.py"


@pytest.fixture(scope="module")
def runtime():
    spec = importlib.util.spec_from_file_location("targethub_file_runtime", RUNTIME_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _operation(protocol: str, operation: str, **params):
    return {
        "session_id": "session-1",
        "resource_id": "resource-1",
        "resource_key": f"{protocol}:board",
        "resource_type": protocol,
        "operation": operation,
        "params": params,
    }


class FakeSocket:
    def getpeername(self):
        return ("192.0.2.10", 21)


class FakeFtp:
    next_passive = ("192.0.2.10", 5001)

    def __init__(self):
        self.sock = FakeSocket()
        self.uploaded = b""
        self.closed = False

    def connect(self, *_args, **_kwargs):
        self.sock = FakeSocket()

    def set_pasv(self, enabled):
        assert enabled is True

    def makepasv(self):
        return self.next_passive

    def login(self, username, password):
        assert username == "lab"
        assert password == "secret"

    def cwd(self, root):
        assert root == "/root"

    def quit(self):
        self.closed = True

    def close(self):
        self.closed = True

    def mlsd(self, path):
        assert path == "/root"
        return iter([("fw.bin", {"type": "file", "size": "4"}), ("logs", {"type": "dir"})])

    def storbinary(self, command, reader, blocksize):
        assert command == "STOR /root/fw.bin"
        assert blocksize <= 1024 * 1024
        chunks = []
        while chunk := reader.read(blocksize):
            chunks.append(chunk)
        self.uploaded = b"".join(chunks)

    def size(self, path):
        assert path == "/root/fw.bin"
        return 4

    def retrbinary(self, command, callback, blocksize):
        assert command == "RETR /root/fw.bin"
        callback(b"data")


def test_ftp_runtime_is_passive_bounded_and_streams_upload_download(runtime, monkeypatch):
    fake = FakeFtp()
    monkeypatch.setattr(runtime.ftplib, "FTP", lambda: fake)
    monkeypatch.setattr(
        runtime,
        "_file_auth_body",
        lambda _config, _payload: {"username": "lab", "password": "secret"},
    )
    source = io.BytesIO(b"data")
    monkeypatch.setattr(
        runtime,
        "_transfer_request",
        lambda *_args, **_kwargs: source,
    )
    monkeypatch.setattr(runtime, "_reserve_download_sink", lambda *_args: None)
    monkeypatch.setattr(runtime, "_StreamingSink", FakeStreamingSink)
    config = {
        "targethub_url": "https://hub.example",
        "credential": "agent-secret",
        "allow_ftp_plaintext_insecure": True,
    }
    metadata = {
        "host": "192.0.2.10",
        "port": 21,
        "passive_port_min": 5000,
        "passive_port_max": 5002,
        "root": "/root",
    }
    ftp = runtime.FtpRuntime()
    try:
        assert ftp.execute(config, _operation("ftp", "open", transport="file", auth={}), metadata)["success"]
        channel = ftp._channels["resource-1"]
        assert channel.client.makepasv() == ("192.0.2.10", 5001)
        FakeFtp.next_passive = ("192.0.2.10", 6000)
        with pytest.raises(OSError, match="range"):
            channel.client.makepasv()
        FakeFtp.next_passive = ("192.0.2.99", 5001)
        with pytest.raises(OSError, match="host changed"):
            channel.client.makepasv()
        FakeFtp.next_passive = ("192.0.2.10", 5001)

        listing = ftp.execute(
            config, _operation("ftp", "list", path="/"), metadata
        )
        assert listing["data"]["entries"][0]["size_bytes"] == 4
        uploaded = ftp.execute(
            config,
            _operation(
                "ftp",
                "upload",
                path="/fw.bin",
                source_url="https://hub.example/source",
                size_bytes=4,
                sha256=hashlib.sha256(b"data").hexdigest(),
            ),
            metadata,
        )
        assert uploaded["success"]
        assert fake.uploaded == b"data"
        downloaded = ftp.execute(
            config,
            _operation("ftp", "download", path="/fw.bin", sink_url="https://hub.example/sink"),
            metadata,
        )
        assert downloaded["success"]
    finally:
        ftp.close_all()
    assert fake.closed


def test_transfer_callbacks_require_configured_https(runtime):
    http_config = {"targethub_url": "http://hub.example", "credential": "secret"}
    with pytest.raises(ValueError, match="HTTPS"):
        runtime._transfer_opener(
            http_config, "http://hub.example/api/v1/agent-file-transfers/id/sink"
        )
    with pytest.raises(ValueError, match="HTTPS"):
        runtime._StreamingSink(
            {"targethub_url": "https://hub.example", "credential": "secret"},
            "http://hub.example/sink",
            1,
        )


def test_ftp_requires_explicit_plaintext_opt_in(runtime, monkeypatch):
    connected = False

    def connect():
        nonlocal connected
        connected = True
        return FakeFtp()

    monkeypatch.setattr(runtime.ftplib, "FTP", connect)
    result = runtime.FtpRuntime().execute(
        {
            "targethub_url": "https://hub.example",
            "credential": "secret",
        },
        _operation("ftp", "open", transport="file", auth={}),
        {
            "host": "192.0.2.10",
            "port": 21,
            "passive_port_min": 5000,
            "passive_port_max": 5002,
            "root": "/root",
        },
    )
    assert result == {
        "success": False,
        "message": "Agent-managed FTP requires explicit allow_ftp_plaintext_insecure",
    }
    assert not connected


class Attributes:
    def __init__(self, mode, size=0, modified=1, inode=1, device=1, uid=1000, gid=1000):
        self.st_mode = mode
        self.st_size = size
        self.st_mtime = modified
        self.st_ino = inode
        self.st_dev = device
        self.st_uid = uid
        self.st_gid = gid


class FakeSftpFile(io.BytesIO):
    def __init__(self, payload=b"", *, attrs=None):
        super().__init__(payload)
        self._attrs = attrs or Attributes(stat.S_IFREG, len(payload), inode=10, device=1)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def stat(self):
        return self._attrs


class FakeSftp:
    def __init__(self):
        self.symlink_path = None
        self.written = b""
        self.closed = False
        self.written = b""
        self._inodes = {
            "/vault": 2,
            "/vault/fw.bin": 3,
        }

    def lstat(self, path):
        if path == self.symlink_path:
            return Attributes(stat.S_IFLNK)
        if path.endswith("fw.bin") or ".targethub-" in path:
            inode = self._inodes.setdefault(path, len(self._inodes) + 10)
            return Attributes(stat.S_IFREG, 4, inode=inode, device=1)
        inode = self._inodes.setdefault(path, len(self._inodes) + 10)
        return Attributes(stat.S_IFDIR, inode=inode, device=1)

    def normalize(self, path):
        if self.symlink_path and path == self.symlink_path:
            return "/outside"
        return path

    def listdir_attr(self, _path):
        regular = Attributes(stat.S_IFREG, 4)
        regular.filename = "fw.bin"
        return [regular]

    def open(self, path, mode):
        assert path == "/vault/fw.bin" or ".targethub-" in path
        inode = self._inodes.setdefault(path, len(self._inodes) + 10)
        if "r" in mode:
            return FakeSftpFile(b"data", attrs=Attributes(stat.S_IFREG, 4, inode=inode, device=1))
        owner = self

        class Writable(FakeSftpFile):
            def __init__(self):
                super().__init__(b"", attrs=Attributes(stat.S_IFREG, 0, inode=inode, device=1))

            def __exit__(self, *_args):
                owner.written = self.getvalue()
                return False

        return Writable()

    def close(self):
        self.closed = True

    def remove(self, _path):
        return None

    def posix_rename(self, source, destination):
        assert ".targethub-" in source
        assert destination == "/vault/fw.bin"


class FakeSshClient:
    def close(self):
        pass


class FakeStreamingSink:
    def __init__(self, _config, _url, size):
        self.size = size
        self.data = bytearray()

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        pass

    def write(self, chunk):
        self.data.extend(chunk)
        return len(chunk)

    def finish(self):
        return {"sha256": hashlib.sha256(self.data).hexdigest()}


def test_sftp_runtime_rejects_traversal_and_symlinks_and_streams(runtime, monkeypatch):
    fake = FakeSftp()
    channel = runtime._SftpChannel("session-1", FakeSshClient(), fake, "/vault")
    sftp = runtime.SftpRuntime()
    sftp._channels["resource-1"] = channel
    config = {"targethub_url": "https://hub.example", "credential": "agent-secret"}
    metadata = {
        "host": "board",
        "port": 22,
        "root": "/vault",
        "host_key_sha256": "SHA256:" + "A" * 43,
    }

    with pytest.raises(ValueError, match="invalid"):
        runtime._remote_file_path("/vault", "/../etc/passwd")
    with pytest.raises(ValueError, match="symlinks"):
        fake.symlink_path = "/vault/link"
        sftp._assert_sftp_path(fake, "/vault/link", directory=False)
    fake.symlink_path = None

    monkeypatch.setattr(
        runtime,
        "_transfer_request",
        lambda *_args, **_kwargs: io.BytesIO(b"data"),
    )
    monkeypatch.setattr(runtime, "_reserve_download_sink", lambda *_args: None)
    monkeypatch.setattr(runtime, "_StreamingSink", FakeStreamingSink)
    listing = sftp.execute(config, _operation("sftp", "list", path="/"), metadata)
    assert listing["data"]["entries"] == [
        {
            "name": "fw.bin",
            "path": "/fw.bin",
            "kind": "file",
            "size_bytes": 4,
            "modified_at": "1970-01-01T00:00:01+00:00",
        }
    ]
    uploaded = sftp.execute(
        config,
        _operation(
            "sftp",
            "upload",
            path="/fw.bin",
            source_url="https://hub.example/source",
            size_bytes=4,
            sha256=hashlib.sha256(b"data").hexdigest(),
        ),
        metadata,
    )
    assert uploaded["success"]
    assert fake.written == b"data"
    download = sftp.execute(
        config,
        _operation("sftp", "download", path="/fw.bin", sink_url="https://hub.example/sink"),
        metadata,
    )
    assert download["success"]
    sftp.close_all()
    assert fake.closed


def test_sftp_rejects_path_swap_after_open(runtime):
    fake = FakeSftp()
    runtime.SftpRuntime._resolve_sftp_path(
        fake, "/vault", "/vault/fw.bin", directory=False
    )

    class SwappedFile(FakeSftpFile):
        def stat(self):
            return Attributes(stat.S_IFREG, 99, inode=999, device=1)

    fake.open = lambda _path, _mode: SwappedFile(b"data")
    with pytest.raises(ValueError, match="changed during open"):
        runtime.SftpRuntime._open_sftp_file(
            fake,
            "/vault/fw.bin",
            "rb",
            Attributes(stat.S_IFREG, 4, inode=3, device=1),
        )


def test_sftp_rejects_open_when_server_identity_missing(runtime):
    class NoStableIdentitySftp(FakeSftp):
        def lstat(self, path):
            result = super().lstat(path)
            result.st_ino = None
            result.st_dev = None
            result.st_mtime = None
            return result

        def open(self, path, mode):
            file = super().open(path, mode)
            file._attrs = Attributes(
                stat.S_IFREG,
                4,
                inode=None,
                device=None,
                modified=None,
            )
            return file

    fake = NoStableIdentitySftp()
    with pytest.raises(ValueError, match="stable file identity"):
        runtime.SftpRuntime._open_sftp_file(fake, "/vault/fw.bin", "rb")


def test_sftp_allows_weak_identity_when_stable_and_rejects_when_changed(runtime):
    class WeakIdentitySftp(FakeSftp):
        def lstat(self, path):
            result = super().lstat(path)
            result.st_ino = None
            result.st_dev = None
            if path.endswith("fw.bin"):
                result.st_mtime = 111
                result.st_uid = 2000
                result.st_gid = 3000
            return result

        def open(self, path, mode):
            self._inodes.setdefault(path, len(self._inodes) + 10)
            if "r" in mode:
                return FakeSftpFile(
                    b"data",
                    attrs=Attributes(
                        stat.S_IFREG,
                        4,
                        inode=None,
                        device=None,
                        modified=111,
                        uid=2000,
                        gid=3000,
                    ),
                )
            return super().open(path, mode)

    weak = WeakIdentitySftp()
    with runtime.SftpRuntime._open_sftp_file(weak, "/vault/fw.bin", "rb") as handle:
        assert handle.read() == b"data"

    class ChangedWeakIdentitySftp(WeakIdentitySftp):
        def open(self, path, mode):
            handle = super().open(path, mode)
            handle._attrs.st_mtime = 999
            return handle

    changed = ChangedWeakIdentitySftp()
    with pytest.raises(ValueError, match="changed during open"):
        runtime.SftpRuntime._open_sftp_file(changed, "/vault/fw.bin", "rb")


def test_file_operation_errors_do_not_leak_exception_text(runtime, monkeypatch):
    class FailingRouter:
        def execute(self, _operation):
            raise ValueError("password=top-secret")

    completed = {}
    monkeypatch.setattr(
        runtime,
        "complete_operation",
        lambda *_args, **kwargs: completed.update(kwargs),
    )
    runtime.run_operation(
        {"credential": "agent-secret"},
        FailingRouter(),
        {
            "id": "operation-1",
            "resource_type": "ftp",
            "operation": "open",
        },
        15,
    )
    assert completed["message"] == "Agent file operation failed: ValueError"
    assert "top-secret" not in completed["message"]
