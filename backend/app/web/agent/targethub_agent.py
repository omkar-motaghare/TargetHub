#!/usr/bin/env python3
"""TargetHub Agent: bridges a TargetHub hub to the hardware attached to this host.

Runs on Linux (including Raspberry Pi / Yocto / BusyBox images) and Windows.
The core is standard-library only. ``pyserial`` is used when installed (needed
for serial ports on Windows); on Linux the agent falls back to termios.

Protocol (all HTTPS JSON, authenticated with the Agent credential):
  * heartbeat  - report hostname and discovered resources
  * poll       - long-poll the hub for the next operation
  * complete   - report an operation result
Operations for different resources run concurrently; power and deploy
operations on the same resource are serialized.
"""

from __future__ import annotations

import argparse
import base64
import copy
import ftplib
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import logging
import os
import posixpath
import random
import re
import shutil
import signal
import socket
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from glob import glob
from pathlib import Path

AGENT_VERSION = "0.3.0"
AGENT_BUILD_SHA256 = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
AGENT_BUILD_ID = f"sha.{AGENT_BUILD_SHA256[:12]}"
AGENT_VERSION_LABEL = f"{AGENT_VERSION}+{AGENT_BUILD_ID}"
IS_WINDOWS = sys.platform.startswith("win")
IS_LINUX = sys.platform.startswith("linux")

if not IS_WINDOWS:  # pragma: no branch - platform specific imports
    import select
    import termios
    from tty import setraw
else:  # pragma: no cover - exercised on Windows only
    select = None  # type: ignore[assignment]
    termios = None  # type: ignore[assignment]
    setraw = None  # type: ignore[assignment]

try:  # optional dependency
    import serial as _pyserial  # type: ignore[import-not-found]
    from serial.tools import list_ports as _list_ports  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - depends on host
    _pyserial = None
    _list_ports = None

try:  # terminal dependency, installed by the Agent installer
    import paramiko as _paramiko
except Exception:  # pragma: no cover - depends on host
    _paramiko = None

try:  # terminal-auth dependency, installed alongside Paramiko
    from cryptography.hazmat.primitives import hashes as _crypto_hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF as _HKDF
except Exception:  # pragma: no cover - depends on host
    _crypto_hashes = None
    _AESGCM = None
    _HKDF = None

log = logging.getLogger("targethub-agent")

DEFAULT_INTERVAL = 15
DEFAULT_REQUEST_TIMEOUT = 15
DEFAULT_OPERATION_POLL_WAIT_SECONDS = 10
DEFAULT_MAX_CONCURRENT_OPERATIONS = 8
DEFAULT_SERIAL_IDLE_TIMEOUT = 900
DEFAULT_TERMINAL_IDLE_TIMEOUT = 30
MAX_RETRY_DELAY = 120
MAX_SERIAL_READ_SIZE = 65536
MAX_SERIAL_READ_WAIT_SECONDS = 5.0
SERIAL_BUFFER_BYTES = 1024 * 1024
SERIAL_COALESCE_SECONDS = 0.03
MAX_USB_DEVICES = 32
MAX_ARTIFACT_BYTES = 256 * 1024 * 1024
DEFAULT_DEPLOY_TIMEOUT = 300
DEFAULT_TUNNEL_START_TIMEOUT = 10.0
MAX_TUNNEL_WRITE_BYTES = 65536
MAX_TELNET_IAC_BUFFER_BYTES = 16384
MAX_FILE_TRANSFER_BYTES = 512 * 1024 * 1024
FILE_TRANSFER_CHUNK_BYTES = 1024 * 1024
FILE_TRANSFER_IDLE_TIMEOUT = 1800.0
TERMINAL_CONNECT_TIMEOUT = 10.0
TERMINAL_BUFFER_BYTES = 1024 * 1024
DEFAULT_GPIO_BASE = "/sys/class/gpio"
DEFAULT_CONFIG_PATH = (
    r"C:\ProgramData\TargetHub\agent\config.json" if IS_WINDOWS else "/etc/targethub-agent/config.json"
)

_ssl_context: ssl.SSLContext | None = None
_stop = threading.Event()

SUPPORTED_BAUDRATES = (1200, 2400, 4800, 9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)


# --------------------------------------------------------------------------- config / http


def load_config(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _secure_path(path: Path) -> None:
    if os.path.lexists(path):
        stat_result = path.lstat()
        if stat.S_ISLNK(stat_result.st_mode) or stat_result.st_nlink != 1:
            raise RuntimeError(f"Refusing to replace linked path: {path}")
        if not IS_WINDOWS and stat_result.st_uid != os.geteuid():
            raise RuntimeError(f"Refusing to replace path not owned by this service: {path}")
        if IS_WINDOWS and getattr(stat_result, "st_file_attributes", 0) & 0x400:
            raise RuntimeError(f"Refusing to replace Windows reparse point: {path}")


def _windows_restrict_file(path: Path) -> None:
    if not IS_WINDOWS:
        return
    completed = subprocess.run(
        [
            "icacls",
            str(path),
            "/inheritance:r",
            "/grant:r",
            "SYSTEM:F",
            "Administrators:F",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("Unable to apply restrictive Windows ACL to Agent state")


def _fsync_directory(path: Path) -> None:
    if IS_WINDOWS:
        return
    descriptor = os.open(path, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_secure_file(path: Path, content: bytes, *, replace: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    parent_stat = path.parent.lstat()
    if stat.S_ISLNK(parent_stat.st_mode):
        raise RuntimeError(f"Refusing to use linked config directory: {path.parent}")
    if not IS_WINDOWS and parent_stat.st_uid != os.geteuid():
        raise RuntimeError(f"Refusing to use config directory not owned by this service: {path.parent}")
    if IS_WINDOWS and getattr(parent_stat, "st_file_attributes", 0) & 0x400:
        raise RuntimeError(f"Refusing to use Windows reparse-point config directory: {path.parent}")
    _secure_path(path)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    temporary = Path(temporary_name)
    try:
        if not IS_WINDOWS:
            os.fchmod(descriptor, 0o600)
        _windows_restrict_file(temporary)
        with os.fdopen(descriptor, "wb") as stream:
            descriptor = -1
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        if replace:
            _secure_path(path)
            os.replace(temporary, path)
            _fsync_directory(path.parent)
        else:
            if path.exists() or path.is_symlink():
                raise FileExistsError(str(path))
            os.rename(temporary, path)
            _fsync_directory(path.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _write_secure_json(path: Path, value: dict) -> None:
    _write_secure_file(
        path,
        json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2).encode("utf-8"),
    )


def save_config(path: Path, config: dict) -> None:
    persisted = copy.deepcopy(config)
    persisted.pop("_managed_routes_ready", None)
    _write_secure_json(path, persisted)


def canonical_json(value: object) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def configure_tls(config: dict) -> None:
    """Use a custom CA bundle for the hub when configured; default verification stays on."""
    global _ssl_context
    ca_bundle = config.get("ca_bundle")
    _ssl_context = ssl.create_default_context(cafile=ca_bundle) if ca_bundle else None


def validate_hub_url(config: dict, allow_insecure: bool) -> None:
    url = str(config.get("targethub_url", ""))
    if url.startswith("https://"):
        return
    if url.startswith("http://") and (allow_insecure or config.get("allow_insecure_http")):
        log.warning("using plain http to reach TargetHub; credentials are not protected")
        return
    raise RuntimeError("targethub_url must be https:// (use allow_insecure_http or --insecure for lab testing)")


def sd_notify(message: str) -> None:
    address = os.environ.get("NOTIFY_SOCKET")
    if not address or not hasattr(socket, "AF_UNIX"):
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.connect(address)
            sock.sendall(message.encode("utf-8"))
    except OSError as exc:
        log.debug("sd_notify failed: %s", exc)


def api_request(
    url: str,
    payload: dict,
    headers: dict | None = None,
    timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict:
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": f"targethub-agent/{AGENT_VERSION}",
            **(headers or {}),
        },
        method="POST",
    )
    try:
        handlers: list = [urllib.request.ProxyHandler({})]
        if url.startswith("https://"):
            handlers.append(urllib.request.HTTPSHandler(context=_ssl_context))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"TargetHub request failed ({exc.code}): {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Unable to reach TargetHub: {exc.reason}") from exc


class ManagedConfigValidationError(ValueError):
    pass


def _managed_paths(config_path: Path) -> dict[str, Path]:
    return {
        "journal": config_path.with_name(f"{config_path.name}.managed-journal.json"),
        "active": config_path.with_name(f"{config_path.name}.managed-active.json"),
        "backup": config_path.with_name(f"{config_path.name}.managed-backup.json"),
        "candidate": config_path.with_name(f"{config_path.name}.managed-candidate.json"),
    }


def _load_managed_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    _secure_path(path)
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ManagedConfigValidationError(f"Invalid managed state file: {path.name}")
    return value


def _config_digest(config: dict) -> str:
    return hashlib.sha256(canonical_json(config)).hexdigest()


def _decode_config_key(value: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, base64.binascii.Error) as exc:
        raise ManagedConfigValidationError("Invalid config signing key") from exc
    if len(raw) != 32:
        raise ManagedConfigValidationError("Invalid config signing key")
    return raw


def _strict_keys(value: object, required: set[str]) -> dict:
    if not isinstance(value, dict) or set(value) != required:
        raise ManagedConfigValidationError("Managed config contains unknown or missing fields")
    return value


def validate_managed_config(value: object) -> dict:
    config = _strict_keys(value, {"schema_version", "resources"})
    if config["schema_version"] != 1 or isinstance(config["schema_version"], bool):
        raise ManagedConfigValidationError("Unsupported managed config schema")
    resources = config["resources"]
    if not isinstance(resources, list) or len(resources) > 256:
        raise ManagedConfigValidationError("Managed resources must be a bounded list")
    keys: set[str] = set()
    for item in resources:
        resource = _strict_keys(
            item, {"resource_key", "resource_type", "display_name", "metadata"}
        )
        resource_key = resource["resource_key"]
        display_name = resource["display_name"]
        resource_type = resource["resource_type"]
        if (
            not isinstance(resource_key, str)
            or not resource_key.strip()
            or len(resource_key) > 255
            or not isinstance(display_name, str)
            or not display_name.strip()
            or len(display_name) > 255
        ):
            raise ManagedConfigValidationError("Managed resource names must be nonblank")
        if resource_key in keys:
            raise ManagedConfigValidationError("Managed resource keys must be unique")
        keys.add(resource_key)
        metadata = resource["metadata"]
        if resource_type == "tunnel":
            if not isinstance(metadata, dict):
                raise ManagedConfigValidationError("Invalid tunnel metadata")
            if (
                set(metadata) == {"host", "port", "protocol"}
                or set(metadata) == {"host", "port", "protocol", "host_key_sha256"}
            ):
                host = metadata["host"]
                port = metadata["port"]
                protocol = metadata.get("protocol")
                if (
                    not isinstance(host, str)
                    or not host.strip()
                    or len(host) > 255
                    or isinstance(port, bool)
                    or not isinstance(port, int)
                    or not 0 < port < 65536
                    or protocol not in {"tcp", "ssh", "telnet", "gdb"}
                ):
                    raise ManagedConfigValidationError("Invalid direct tunnel")
                if protocol == "ssh":
                    if set(metadata) != {
                        "host",
                        "port",
                        "protocol",
                        "host_key_sha256",
                    } or not _valid_host_key(metadata.get("host_key_sha256")):
                        raise ManagedConfigValidationError(
                            "SSH tunnel requires a SHA256 host-key fingerprint"
                        )
                    metadata["host_key_sha256"] = _normalize_host_key(
                        metadata["host_key_sha256"]
                    )
                elif set(metadata) != {"host", "port", "protocol"}:
                    raise ManagedConfigValidationError("Tunnel metadata is not strict")
            elif set(metadata) == {"profile_id"}:
                _validate_profile_id(metadata["profile_id"])
            else:
                raise ManagedConfigValidationError("Tunnel metadata is not strict")
        elif resource_type == "ftp":
            if set(metadata) == {"profile_id"}:
                _validate_profile_id(metadata["profile_id"])
            elif set(metadata) != {
                "host",
                "port",
                "passive_port_min",
                "passive_port_max",
                "root",
            }:
                raise ManagedConfigValidationError("FTP metadata is not strict")
            else:
                _validate_transfer_destination(metadata, "ftp")
        elif resource_type == "sftp":
            if set(metadata) == {"profile_id"}:
                _validate_profile_id(metadata["profile_id"])
            elif set(metadata) != {"host", "port", "root", "host_key_sha256"}:
                raise ManagedConfigValidationError("SFTP metadata is not strict")
            else:
                _validate_transfer_destination(metadata, "sftp")
                if not _valid_host_key(metadata.get("host_key_sha256")):
                    raise ManagedConfigValidationError(
                        "SFTP requires a SHA256 host-key fingerprint"
                    )
                metadata["host_key_sha256"] = _normalize_host_key(
                    metadata["host_key_sha256"]
                )
        elif resource_type == "deploy":
            metadata = _strict_keys(metadata, {"profile_id"})
            _validate_profile_id(metadata["profile_id"])
        else:
            raise ManagedConfigValidationError("Unsupported centrally managed resource type")
    return config


def _validate_transfer_destination(metadata: dict, protocol: str) -> None:
    host = metadata.get("host")
    port = metadata.get("port")
    root = metadata.get("root")
    if (
        not isinstance(host, str)
        or not host.strip()
        or len(host) > 255
        or isinstance(port, bool)
        or not isinstance(port, int)
        or not 0 < port < 65536
        or not isinstance(root, str)
        or not root.startswith("/")
        or len(root) > 4096
        or "\\" in root
        or "\0" in root
        or (root != "/" and (root.endswith("/") or "//" in root))
        or any(part in {".", ".."} for part in root.split("/")[1:] if part)
    ):
        raise ManagedConfigValidationError(f"Invalid {protocol.upper()} destination")
    if protocol == "ftp":
        minimum = metadata.get("passive_port_min")
        maximum = metadata.get("passive_port_max")
        if (
            isinstance(minimum, bool)
            or isinstance(maximum, bool)
            or not isinstance(minimum, int)
            or not isinstance(maximum, int)
            or not 0 < minimum <= maximum < 65536
        ):
            raise ManagedConfigValidationError("Invalid FTP passive port range")


def _validate_profile_id(profile_id: object) -> None:
    if (
        not isinstance(profile_id, str)
        or not profile_id.strip()
        or len(profile_id) > 128
    ):
        raise ManagedConfigValidationError("Invalid profile ID")


def _valid_host_key(value: object) -> bool:
    if not isinstance(value, str) or not value.startswith("SHA256:"):
        return False
    try:
        raw = base64.urlsafe_b64decode(value[7:] + "=" * (-len(value[7:]) % 4))
    except (ValueError, base64.binascii.Error):
        return False
    return len(raw) == 32


def _normalize_host_key(value: object) -> str:
    if not isinstance(value, str) or not value.startswith("SHA256:"):
        raise ValueError("invalid host-key fingerprint")
    raw = base64.urlsafe_b64decode(value[7:] + "=" * (-len(value[7:]) % 4))
    if len(raw) != 32:
        raise ValueError("invalid host-key fingerprint")
    return "SHA256:" + base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def verify_signed_managed_config(signed: object, config: dict) -> dict:
    package = _strict_keys(signed, {"envelope", "signature"})
    envelope = _strict_keys(
        package["envelope"],
        {
            "agent_id",
            "version",
            "schema_version",
            "config",
            "config_sha256",
            "issued_at",
        },
    )
    signature = package["signature"]
    if (
        not isinstance(signature, str)
        or not signature.startswith("hmac-sha256:")
        or len(signature) != 76
    ):
        raise ManagedConfigValidationError("Invalid config signature")
    if envelope["agent_id"] != config.get("agent_id"):
        raise ManagedConfigValidationError("Config belongs to a different Agent")
    version = envelope["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ManagedConfigValidationError("Invalid config version")
    if envelope["schema_version"] != 1:
        raise ManagedConfigValidationError("Unsupported config envelope schema")
    if not isinstance(envelope["issued_at"], str) or not envelope["issued_at"]:
        raise ManagedConfigValidationError("Invalid config issuance timestamp")
    managed = validate_managed_config(envelope["config"])
    if envelope["config_sha256"] != _config_digest(managed):
        raise ManagedConfigValidationError("Managed config digest mismatch")
    signing_key = config.get("config_signing_key")
    if not isinstance(signing_key, str) or not signing_key:
        raise ManagedConfigValidationError("Agent has no config signing key")
    expected = hmac.new(
        _decode_config_key(signing_key), canonical_json(envelope), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(signature, f"hmac-sha256:{expected}"):
        raise ManagedConfigValidationError("Managed config signature mismatch")
    return envelope


def resolve_managed_resources(config: dict, managed: dict | None = None) -> list[dict]:
    desired = validate_managed_config(
        managed if managed is not None else config.get("managed_config", {"schema_version": 1, "resources": []})
    )
    local_keys = {str(item.get("resource_key")) for item in config.get("resources", [])}
    destinations = config.get("managed_tunnel_destinations") or []
    profiles = config.get("allowed_profiles") or {}
    if not isinstance(destinations, list) or not isinstance(profiles, dict):
        raise ManagedConfigValidationError("Local managed policy is invalid")
    approved_destinations = {
        (
            item.get("host"),
            item.get("port"),
            item.get("protocol"),
            _normalize_host_key(item.get("host_key_sha256"))
            if item.get("protocol") == "ssh"
            else None,
        )
        for item in destinations
        if (
            isinstance(item, dict)
            and set(item)
            in (
                {"host", "port", "protocol"},
                {"host", "port", "protocol", "host_key_sha256"},
            )
            and isinstance(item.get("host"), str)
            and bool(item["host"].strip())
            and isinstance(item.get("port"), int)
            and not isinstance(item["port"], bool)
            and 0 < item["port"] < 65536
            and item.get("protocol") in {"tcp", "ssh", "telnet", "gdb"}
            and (
                item.get("protocol") != "ssh"
                or _valid_host_key(item.get("host_key_sha256"))
            )
        )
    }
    resolved: list[dict] = []
    for resource in desired["resources"]:
        key = resource["resource_key"]
        if key in local_keys:
            raise ManagedConfigValidationError(
                f"Managed resource key collides with local resource: {key}"
            )
        metadata = resource["metadata"]
        if resource["resource_type"] in {"ftp", "sftp"} and "profile_id" not in metadata:
            try:
                _validate_transfer_destination(metadata, resource["resource_type"])
                try:
                    address = ipaddress.ip_address(str(metadata.get("host")))
                except ValueError:
                    address = None
            except ManagedConfigValidationError:
                raise
            locally_allowed = bool(
                address
                and address.is_private
                and not address.is_loopback
                and not address.is_link_local
                and not address.is_multicast
            )
            configured = config.get("managed_file_destinations") or []
            if configured:
                locally_allowed = metadata in configured
            if not locally_allowed:
                raise ManagedConfigValidationError(
                    f"Direct {resource['resource_type'].upper()} destination is not locally approved: {key}"
                )
            local_metadata = dict(metadata)
        elif metadata.get("protocol") in {"tcp", "ssh", "telnet", "gdb"}:
            destination = (
                metadata.get("host"),
                metadata.get("port"),
                metadata.get("protocol"),
                metadata.get("host_key_sha256")
                if metadata.get("protocol") == "ssh"
                else None,
            )
            locally_allowed = destination in approved_destinations
            if not destinations:
                try:
                    address = ipaddress.ip_address(str(metadata.get("host")))
                except ValueError:
                    address = None
                locally_allowed = bool(
                    address
                    and address.is_private
                    and not address.is_loopback
                    and not address.is_link_local
                    and not address.is_multicast
                )
            if not locally_allowed:
                raise ManagedConfigValidationError(
                    f"Direct tunnel destination is not locally approved: {key}"
                )
            local_metadata = dict(metadata)
        else:
            profile_id = metadata["profile_id"]
            profile = profiles.get(profile_id)
            if not isinstance(profile, dict):
                raise ManagedConfigValidationError(f"Profile is not locally approved: {profile_id}")
            if profile.get("resource_type") != resource["resource_type"]:
                raise ManagedConfigValidationError(f"Profile type mismatch: {profile_id}")
            if resource["resource_type"] == "deploy":
                command = profile.get("command")
                if (
                    not isinstance(command, list)
                    or not command
                    or not all(isinstance(part, str) and part for part in command)
                ):
                    raise ManagedConfigValidationError(
                        f"Deploy profile has no local command: {profile_id}"
                    )
                local_metadata = {
                    item_key: copy.deepcopy(item_value)
                    for item_key, item_value in profile.items()
                    if item_key != "resource_type"
                }
            elif resource["resource_type"] == "tunnel":
                port = profile.get("port")
                host = profile.get("host")
                if (
                    not isinstance(host, str)
                    or not host.strip()
                    or isinstance(port, bool)
                    or not isinstance(port, int)
                    or not 0 < port < 65536
                ):
                    raise ManagedConfigValidationError(
                        f"Tunnel profile has no local destination: {profile_id}"
                    )
                protocol = profile.get("protocol", "tcp")
                if protocol not in {"tcp", "ssh", "telnet", "gdb"}:
                    raise ManagedConfigValidationError(
                        f"Tunnel profile has invalid protocol: {profile_id}"
                    )
                if protocol == "ssh" and not _valid_host_key(
                    profile.get("host_key_sha256")
                ):
                    raise ManagedConfigValidationError(
                        f"SSH profile has no valid host-key fingerprint: {profile_id}"
                    )
                local_metadata = {
                    item_key: copy.deepcopy(item_value)
                    for item_key, item_value in profile.items()
                    if item_key != "resource_type"
                }
                if protocol == "ssh":
                    local_metadata["host_key_sha256"] = _normalize_host_key(
                        profile.get("host_key_sha256")
                    )
            else:
                required = (
                    {"host", "port", "passive_port_min", "passive_port_max", "root"}
                    if resource["resource_type"] == "ftp"
                    else {"host", "port", "root", "host_key_sha256"}
                )
                if not isinstance(profile, dict) or not required.issubset(profile):
                    raise ManagedConfigValidationError(
                        f"{resource['resource_type'].upper()} profile is incomplete: {profile_id}"
                    )
                local_metadata = {
                    item_key: copy.deepcopy(item_value)
                    for item_key, item_value in profile.items()
                    if item_key != "resource_type"
                }
                try:
                    _validate_transfer_destination(local_metadata, resource["resource_type"])
                except ManagedConfigValidationError as exc:
                    raise ManagedConfigValidationError(
                        f"{resource['resource_type'].upper()} profile is invalid: {profile_id}"
                    ) from exc
                if resource["resource_type"] == "sftp":
                    if not _valid_host_key(profile.get("host_key_sha256")):
                        raise ManagedConfigValidationError(
                            f"SFTP profile has no valid host-key fingerprint: {profile_id}"
                        )
                    local_metadata["host_key_sha256"] = _normalize_host_key(
                        profile["host_key_sha256"]
                    )
        resolved.append(
            {
                "resource_key": key,
                "resource_type": resource["resource_type"],
                "display_name": resource["display_name"],
                "metadata": local_metadata,
                "available": True,
            }
        )
    return resolved


def summarize_profiles(config: dict) -> list[dict]:
    profiles = config.get("allowed_profiles") or {}
    if not isinstance(profiles, dict):
        return []
    summary: list[dict] = []
    for profile_id in sorted(profiles):
        profile = profiles[profile_id]
        if not isinstance(profile, dict):
            continue
        resource_type = profile.get("resource_type")
        deploy_command = profile.get("command")
        usable_deploy = (
            resource_type == "deploy"
            and isinstance(deploy_command, list)
            and bool(deploy_command)
            and all(isinstance(item, str) and item for item in deploy_command)
        )
        usable_tunnel = (
            resource_type == "tunnel"
            and isinstance(profile.get("host"), str)
            and bool(profile["host"].strip())
            and isinstance(profile.get("port"), int)
            and not isinstance(profile.get("port"), bool)
            and 0 < profile["port"] < 65536
            and (
                profile.get("protocol", "tcp") != "ssh"
                or _valid_host_key(profile.get("host_key_sha256"))
            )
        )
        usable_ftp = resource_type == "ftp"
        usable_sftp = resource_type == "sftp"
        try:
            if usable_ftp or usable_sftp:
                _validate_transfer_destination(profile, resource_type)
                if usable_sftp and not _valid_host_key(profile.get("host_key_sha256")):
                    usable_sftp = False
        except ManagedConfigValidationError:
            usable_ftp = False
            usable_sftp = False
        if usable_tunnel or usable_deploy or usable_ftp or usable_sftp:
            summary.append({"profile_id": profile_id, "resource_type": resource_type})
    return summary[:256]


def _config_active_version(config_path: Path) -> int:
    marker = _load_managed_json(_managed_paths(config_path)["active"])
    version = marker.get("version", 0) if marker else 0
    return version if isinstance(version, int) and version >= 0 else 0


_MANAGED_ROOT_KEYS = {
    "managed_config",
    "managed_applied_version",
    "managed_applied_digest",
}


def _replace_managed_root_state(target: dict, source: dict) -> None:
    target["_managed_routes_ready"] = False
    for key in _MANAGED_ROOT_KEYS:
        if key in source:
            target[key] = copy.deepcopy(source[key])
        else:
            target.pop(key, None)


def _managed_generation_ready(config: dict, config_path: Path) -> bool:
    if not config.get("managed_config"):
        return True
    active = _load_managed_json(_managed_paths(config_path)["active"])
    return bool(
        active
        and active.get("version") == config.get("managed_applied_version")
        and active.get("digest") == config.get("managed_applied_digest")
    )


def ensure_supported_platform() -> None:
    if not (IS_LINUX or IS_WINDOWS):
        raise RuntimeError("TargetHub Agent supports Linux and Windows hosts")


# Backwards-compatible name used by older installers/tests.
ensure_linux = ensure_supported_platform


# --------------------------------------------------------------------------- discovery


def _read_sysfs_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def discover_usb_devices(hostname: str) -> list[dict]:
    devices: list[dict] = []
    for path in sorted(glob("/sys/bus/usb/devices/*")):
        entry = Path(path)
        vendor_id = _read_sysfs_text(entry / "idVendor")
        if not vendor_id or entry.name.startswith("usb"):
            continue
        product = _read_sysfs_text(entry / "product") or entry.name
        devices.append(
            {
                "resource_key": f"usb:{entry.name}",
                "resource_type": "usb_device",
                "display_name": product,
                "metadata": {
                    "vendor_id": vendor_id,
                    "product_id": _read_sysfs_text(entry / "idProduct"),
                    "product": product,
                    "hostname": hostname,
                },
                "available": True,
            }
        )
        if len(devices) >= MAX_USB_DEVICES:
            break
    return devices


def _windows_com_ports() -> list[dict]:  # pragma: no cover - Windows only
    ports: list[dict] = []
    if _list_ports is not None:
        for info in sorted(_list_ports.comports(), key=lambda item: item.device):
            ports.append(
                {
                    "path": info.device,
                    "description": info.description or info.device,
                    "vendor_id": f"{info.vid:04x}" if info.vid is not None else "",
                    "product_id": f"{info.pid:04x}" if info.pid is not None else "",
                    "serial_number": info.serial_number or "",
                }
            )
        return ports
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
            index = 0
            while True:
                try:
                    _name, value, _kind = winreg.EnumValue(key, index)
                except OSError:
                    break
                ports.append({"path": str(value), "description": str(value)})
                index += 1
    except OSError:
        pass
    return sorted(ports, key=lambda item: item["path"])


def _serial_resource(path: str, display: str, metadata: dict) -> dict:
    return {
        "resource_key": path,
        "resource_type": "serial",
        "display_name": display,
        "metadata": metadata,
        "available": True,
    }


def discover_resources(config: dict) -> list[dict]:
    resources: list[dict] = []
    hostname = socket.gethostname()

    if IS_WINDOWS:  # pragma: no cover - Windows only
        for port in _windows_com_ports():
            resources.append(
                _serial_resource(
                    port["path"],
                    f"{port['path']} ({port.get('description') or 'serial'})",
                    {**port, "hostname": hostname},
                )
            )
    else:
        # Prefer stable /dev/serial/by-id paths when available. They are often
        # symlinks to the same devices exposed as /dev/ttyUSB* or /dev/ttyACM*.
        serial_candidates = sorted(
            set(glob("/dev/serial/by-id/*") + glob("/dev/ttyUSB*") + glob("/dev/ttyACM*"))
        )
        seen_serial_devices: set[str] = set()
        stable = [path for path in serial_candidates if path.startswith("/dev/serial/by-id/")]
        fallback = [path for path in serial_candidates if not path.startswith("/dev/serial/by-id/")]
        for path in stable + fallback:
            try:
                physical_path = os.path.realpath(path)
            except OSError:
                physical_path = path
            if physical_path in seen_serial_devices:
                continue
            seen_serial_devices.add(physical_path)
            resources.append(
                _serial_resource(
                    path,
                    Path(path).name,
                    {"path": path, "physical_path": physical_path, "hostname": hostname},
                )
            )

        for path in sorted(glob("/sys/class/net/*")):
            name = Path(path).name
            if name == "lo":
                continue
            resources.append(
                {
                    "resource_key": f"net:{name}",
                    "resource_type": "network_interface",
                    "display_name": name,
                    "metadata": {"interface": name, "hostname": hostname},
                    "available": True,
                }
            )

        resources.extend(discover_usb_devices(hostname))

    for item in config.get("resources", []):
        resources.append(
            {
                "resource_key": item["resource_key"],
                "resource_type": item.get("resource_type", "custom"),
                "display_name": item.get("display_name", item["resource_key"]),
                "metadata": _public_metadata(item.get("metadata", {})),
                "available": item.get("available", True),
            }
        )

    try:
        managed_resources = (
            resolve_managed_resources(config)
            if config.get("_managed_routes_ready", True)
            else []
        )
        for item in managed_resources:
            managed = copy.deepcopy(item)
            if item["resource_type"] in {"ftp", "sftp"}:
                keys = ("host", "port")
                if item["resource_type"] == "ftp":
                    keys += ("passive_port_min", "passive_port_max")
                else:
                    keys += ("host_key_sha256",)
                managed["metadata"] = {
                    key: item["metadata"][key]
                    for key in keys
                    if key in item["metadata"]
                }
            elif item["metadata"].get("protocol") in {"tcp", "ssh", "telnet", "gdb"}:
                keys = ("host", "port", "protocol")
                if item["metadata"].get("protocol") == "ssh":
                    keys += ("host_key_sha256",)
                managed["metadata"] = {key: item["metadata"][key] for key in keys}
            else:
                profile_id = next(
                    (
                        resource["metadata"]["profile_id"]
                        for resource in config.get("managed_config", {}).get("resources", [])
                        if resource.get("resource_key") == item["resource_key"]
                    ),
                    "",
                )
                managed["metadata"] = {"profile_id": profile_id}
            resources.append(managed)
    except ManagedConfigValidationError as exc:
        log.warning("managed resource discovery skipped: %s", exc)

    return resources


# Local-only keys that must never be reported to the hub (commands, credentials).
_PRIVATE_METADATA_KEYS = {
    "command",
    "executable",
    "env",
    "api_key",
    "api_key_env",
    "password",
    "passphrase",
    "private_key",
    "username",
    "secret",
    "token",
    "root",
}


def _public_metadata(metadata: dict) -> dict:
    return {key: value for key, value in (metadata or {}).items() if key not in _PRIVATE_METADATA_KEYS}


# --------------------------------------------------------------------------- hub protocol


def _redact(value: str, secrets: list[str]) -> str:
    output = value
    for secret in secrets:
        if secret:
            output = output.replace(secret, "******")
    return output


def _next_retry_delay(previous_delay: int) -> int:
    if previous_delay <= 0:
        return 5
    return min(previous_delay * 2, MAX_RETRY_DELAY)


def _is_fatal_enrollment_error(error: Exception) -> bool:
    message = str(error).lower()
    markers = (
        "invalid enrollment token",
        "already been used",
        "expired",
    )
    return any(marker in message for marker in markers)


def enroll(config: dict, config_path: Path, request_timeout: int = DEFAULT_REQUEST_TIMEOUT) -> None:
    targethub_url = config["targethub_url"].rstrip("/")
    token = config.get("enrollment_token")
    if not token:
        return

    # The token is single use: prove the credential can be persisted before spending it.
    save_config(config_path, config)
    result = api_request(
        f"{targethub_url}/api/v1/agents/enroll",
        {
            "token": token,
            "hostname": socket.gethostname(),
        },
        timeout=request_timeout,
    )
    config["agent_id"] = result["agent"]["id"]
    config["credential"] = result["credential"]
    signing_key = result.get("config_signing_key")
    if signing_key:
        _decode_config_key(signing_key)
        config["config_signing_key"] = signing_key
    config.pop("enrollment_token", None)
    save_config(config_path, config)
    log.info("Enrolled Agent %s", config["agent_id"])


def heartbeat(
    config: dict,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
    resources: list[dict] | None = None,
) -> None:
    targethub_url = config["targethub_url"].rstrip("/")
    agent_id = config["agent_id"]
    credential = config["credential"]
    api_request(
        f"{targethub_url}/api/v1/agents/{agent_id}/heartbeat",
        {
            "hostname": socket.gethostname(),
            "resources": resources if resources is not None else discover_resources(config),
            "agent_version": AGENT_VERSION_LABEL,
            "agent_build_id": AGENT_BUILD_ID,
            "agent_sha256": AGENT_BUILD_SHA256,
            "platform": sys.platform,
            "profiles": summarize_profiles(config),
        },
        {"Authorization": f"Bearer {credential}"},
        timeout=request_timeout,
    )


def poll_operation(
    config: dict,
    *,
    wait_seconds: int,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict:
    targethub_url = config["targethub_url"].rstrip("/")
    agent_id = config["agent_id"]
    credential = config["credential"]
    lease_seconds = max(10, min(120, wait_seconds * 3))
    return api_request(
        f"{targethub_url}/api/v1/agents/{agent_id}/operations/poll",
        {
            "wait_seconds": wait_seconds,
            "lease_seconds": lease_seconds,
        },
        {"Authorization": f"Bearer {credential}"},
        timeout=request_timeout,
    )


def complete_operation(
    config: dict,
    *,
    operation_id: str,
    success: bool,
    message: str,
    data: dict | None = None,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict:
    targethub_url = config["targethub_url"].rstrip("/")
    agent_id = config["agent_id"]
    credential = config["credential"]
    return api_request(
        f"{targethub_url}/api/v1/agents/{agent_id}/operations/{operation_id}/complete",
        {
            "success": success,
            "message": message,
            "data": data or {},
        },
        {"Authorization": f"Bearer {credential}"},
        timeout=request_timeout,
    )


def _config_url(config: dict, suffix: str) -> str:
    return (
        f"{str(config['targethub_url']).rstrip('/')}/api/v1/agents/"
        f"{config['agent_id']}/config/{suffix}"
    )


def _agent_auth(config: dict) -> dict:
    return {"Authorization": f"Bearer {config['credential']}"}


def issue_config_signing_key(
    config: dict, config_path: Path, request_timeout: int = DEFAULT_REQUEST_TIMEOUT
) -> bool:
    if config.get("config_signing_key"):
        return False
    response = api_request(
        _config_url(config, "signing-key"),
        {},
        _agent_auth(config),
        timeout=request_timeout,
    )
    key = response.get("config_signing_key")
    if not isinstance(key, str) or not key:
        raise RuntimeError("TargetHub did not return a config signing key")
    _decode_config_key(key)
    updated = copy.deepcopy(config)
    updated["config_signing_key"] = key
    save_config(config_path, updated)
    config["config_signing_key"] = key
    return True


def pull_managed_config(
    config: dict,
    config_path: Path,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict | None:
    return api_request(
        _config_url(config, "pull"),
        {"applied_version": _config_active_version(config_path)},
        _agent_auth(config),
        timeout=request_timeout,
    ).get("config")


def report_managed_apply(
    config: dict,
    version: int,
    status: str,
    digest: str,
    message: str = "",
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> dict:
    safe_message = "".join(character if ord(character) >= 32 else " " for character in message)[
        :512
    ]
    return api_request(
        _config_url(config, "apply"),
        {
            "version": version,
            "status": status,
            "message": safe_message,
            "digest": digest,
        },
        _agent_auth(config),
        timeout=request_timeout,
    )


def _managed_checkpoint(stage: str) -> None:
    # Kept as a narrow fault-injection seam for crash recovery tests.
    return None


def _unlink_secure(path: Path) -> None:
    if not path.exists() and not path.is_symlink():
        return
    _secure_path(path)
    path.unlink()
    _fsync_directory(path.parent)


def _clear_apply_transaction(paths: dict[str, Path]) -> None:
    _unlink_secure(paths["journal"])
    _unlink_secure(paths["backup"])
    _unlink_secure(paths["candidate"])


def _report_best_effort(
    config: dict,
    version: int,
    status: str,
    digest: str,
    message: str,
    request_timeout: int,
) -> bool:
    try:
        report_managed_apply(
            config, version, status, digest, message, request_timeout=request_timeout
        )
        return True
    except Exception as exc:
        log.warning(
            _redact(
                f"managed config report failed: {exc}",
                [
                    str(config.get("credential", "")),
                    str(config.get("config_signing_key", "")),
                ],
            )
        )
        return False


def apply_signed_managed_config(
    config: dict,
    config_path: Path,
    signed: dict,
    router: object | None = None,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> bool:
    paths = _managed_paths(config_path)
    journal: dict | None = None
    active_written = False
    old_config = copy.deepcopy(config)
    try:
        envelope = verify_signed_managed_config(signed, config)
        version = envelope["version"]
        digest = envelope["config_sha256"]
        current = _config_active_version(config_path)
        active = _load_managed_json(paths["active"])
        if version == current and active and active.get("digest") == digest:
            return _managed_generation_ready(config, config_path)
        if version <= current:
            log.warning("ignoring stale managed config version %s", version)
            return False
        candidate = copy.deepcopy(config)
        candidate["managed_config"] = copy.deepcopy(envelope["config"])
        candidate["managed_applied_version"] = version
        candidate["managed_applied_digest"] = digest
        resolve_managed_resources(candidate)
        _write_secure_json(paths["backup"], old_config)
        _write_secure_json(paths["candidate"], candidate)
        _managed_checkpoint("candidate_written")
        journal = {
            "state": "pending",
            "old_version": current,
            "old_digest": old_config.get("managed_applied_digest"),
            "new_version": version,
            "new_digest": digest,
        }
        _write_secure_json(paths["journal"], journal)
        _managed_checkpoint("before_swap")
        _replace_managed_root_state(config, candidate)
        save_config(config_path, candidate)
        if router is not None:
            router.set_managed_ready(False)  # type: ignore[attr-defined]
            router.set_config(candidate)  # type: ignore[attr-defined]
        _managed_checkpoint("after_swap")
        _write_secure_json(
            paths["active"], {"version": version, "digest": digest}
        )
        active_written = True
        config["_managed_routes_ready"] = False
        if router is not None:
            router.set_managed_ready(False)  # type: ignore[attr-defined]
        _managed_checkpoint("active_marked")
        try:
            report_managed_apply(
                config,
                version,
                "applied",
                digest,
                "Managed config applied",
                request_timeout=request_timeout,
            )
        except Exception:
            log.warning("managed config is active but report acknowledgement is pending")
            return False
        _managed_checkpoint("report_acknowledged")
        config["_managed_routes_ready"] = True
        if router is not None:
            router.set_managed_ready(True)  # type: ignore[attr-defined]
        _clear_apply_transaction(paths)
        return True
    except ManagedConfigValidationError as exc:
        if journal is None:
            if "envelope" in locals():
                _report_best_effort(
                    config,
                    int(envelope["version"]),
                    "failed",
                    str(envelope["config_sha256"]),
                    str(exc),
                    request_timeout,
                )
        else:
            save_config(config_path, old_config)
            _replace_managed_root_state(config, old_config)
            ready = _managed_generation_ready(config, config_path)
            config["_managed_routes_ready"] = ready
            if router is not None:
                router.set_config(old_config)  # type: ignore[attr-defined]
                router.set_managed_ready(ready)  # type: ignore[attr-defined]
            _report_best_effort(
                config,
                int(journal["new_version"]),
                "rolled_back",
                str(journal["new_digest"]),
                str(exc),
                request_timeout,
            )
            _clear_apply_transaction(paths)
        log.warning("managed config rejected: %s", exc)
        return False
    except Exception as exc:
        if active_written:
            log.warning(
                _redact(
                    "managed config remains pending after a durable active marker",
                    [
                        str(config.get("credential", "")),
                        str(config.get("config_signing_key", "")),
                    ],
                )
            )
            return False
        if journal is not None:
            try:
                save_config(config_path, old_config)
                _replace_managed_root_state(config, old_config)
                ready = _managed_generation_ready(config, config_path)
                config["_managed_routes_ready"] = ready
                if router is not None:
                    router.set_config(old_config)  # type: ignore[attr-defined]
                    router.set_managed_ready(ready)  # type: ignore[attr-defined]
            finally:
                _report_best_effort(
                    config,
                    int(journal["new_version"]),
                    "rolled_back",
                    str(journal["new_digest"]),
                    f"Managed config apply failed: {exc.__class__.__name__}",
                    request_timeout,
                )
        if journal is not None:
            _clear_apply_transaction(paths)
        elif "envelope" in locals():
            _report_best_effort(
                config,
                int(envelope["version"]),
                "failed",
                str(envelope["config_sha256"]),
                f"Managed config apply failed: {exc.__class__.__name__}",
                request_timeout,
            )
        log.warning(
            _redact(
                f"managed config apply error: {exc}",
                [
                    str(config.get("credential", "")),
                    str(config.get("config_signing_key", "")),
                ],
            )
        )
        return False


def reconcile_managed_config(
    config: dict,
    config_path: Path,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> bool:
    paths = _managed_paths(config_path)
    journal = _load_managed_json(paths["journal"])
    if journal is None:
        return _managed_generation_ready(config, config_path)
    active = _load_managed_json(paths["active"])
    committed = bool(
        active
        and active.get("version") == journal.get("new_version")
        and active.get("digest") == journal.get("new_digest")
    )
    if committed:
        if _report_best_effort(
            config,
            int(journal["new_version"]),
            "applied",
            str(journal["new_digest"]),
            "Managed config apply recovered",
            request_timeout,
        ):
            _clear_apply_transaction(paths)
            return True
        return False
    backup = _load_managed_json(paths["backup"])
    if backup is None:
        return False
    save_config(config_path, backup)
    _replace_managed_root_state(config, backup)
    acknowledged = _report_best_effort(
        config,
        int(journal["new_version"]),
        "rolled_back",
        str(journal["new_digest"]),
        "Interrupted managed config apply restored previous generation",
        request_timeout,
    )
    if acknowledged:
        _clear_apply_transaction(paths)
    ready = _managed_generation_ready(config, config_path)
    config["_managed_routes_ready"] = ready
    return ready


def sync_managed_config(
    config: dict,
    config_path: Path,
    router: object | None = None,
    request_timeout: int = DEFAULT_REQUEST_TIMEOUT,
) -> bool:
    if _load_managed_json(_managed_paths(config_path)["journal"]) is not None:
        ready = reconcile_managed_config(config, config_path, request_timeout)
        config["_managed_routes_ready"] = ready
        if router is not None:
            router.set_config(config)  # type: ignore[attr-defined]
            router.set_managed_ready(ready)  # type: ignore[attr-defined]
        if _load_managed_json(_managed_paths(config_path)["journal"]) is not None:
            return False
    issue_config_signing_key(config, config_path, request_timeout)
    signed = pull_managed_config(config, config_path, request_timeout)
    if signed is None:
        return False
    return apply_signed_managed_config(
        config, config_path, signed, router, request_timeout
    )


# --------------------------------------------------------------------------- serial


class _PosixPort:
    """Raw tty access through termios (Linux fallback when pyserial is absent)."""

    def __init__(self, path: str, baudrate: int) -> None:
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            speed = getattr(termios, f"B{baudrate}", termios.B115200)
            attributes = termios.tcgetattr(self.fd)
            attributes[4] = speed
            attributes[5] = speed
            termios.tcsetattr(self.fd, termios.TCSANOW, attributes)
            setraw(self.fd)
        except (OSError, termios.error):
            os.close(self.fd)
            raise

    def read(self, size: int, timeout: float) -> bytes:
        readable, _, _ = select.select([self.fd], [], [], max(0.0, timeout))
        if not readable:
            return b""
        try:
            return os.read(self.fd, size)
        except BlockingIOError:
            return b""

    def write(self, data: bytes) -> int:
        total = 0
        deadline = time.monotonic() + 5
        while total < len(data):
            try:
                total += os.write(self.fd, data[total:])
            except BlockingIOError:
                if time.monotonic() > deadline:
                    break
                select.select([], [self.fd], [], 0.1)
        return total

    def close(self) -> None:
        os.close(self.fd)


class _PySerialPort:  # pragma: no cover - exercised where pyserial is installed
    def __init__(self, path: str, baudrate: int) -> None:
        self.port = _pyserial.Serial(path, baudrate=baudrate, timeout=0.2, write_timeout=5)

    def read(self, size: int, timeout: float) -> bytes:
        self.port.timeout = max(0.01, timeout)
        waiting = self.port.in_waiting
        return self.port.read(max(1, min(size, waiting or 1)))

    def write(self, data: bytes) -> int:
        return int(self.port.write(data) or 0)

    def close(self) -> None:
        self.port.close()


def open_serial_port(path: str, baudrate: int):
    if _pyserial is not None:
        return _PySerialPort(path, baudrate)
    if IS_WINDOWS:  # pragma: no cover - Windows only
        raise OSError("pyserial is required for serial ports on Windows (pip install pyserial)")
    return _PosixPort(path, baudrate)


class VirtualBoard:
    """Built-in simulated target for ``sim://`` serial resources.

    Behaves like a small embedded board: prints a boot log, offers a shell
    prompt and answers a few commands, so the full console path can be
    exercised on any OS without hardware.
    """

    PROMPT = "board> "

    def __init__(self, name: str) -> None:
        self.name = name
        self.booted_at = time.monotonic()
        self._line = ""

    def boot_banner(self) -> str:
        return (
            "\r\n[    0.000000] TargetHub virtual board booting\r\n"
            f"[    0.010000] Machine model: {self.name}\r\n"
            "[    0.120000] console: ttyS0 ready\r\n"
            "[simulated] serial console ready\r\n"
            f"{self.PROMPT}"
        )

    def feed(self, text: str) -> str:
        output = []
        for char in text:
            if char in "\r\n":
                command = self._line.strip()
                self._line = ""
                output.append("\r\n")
                if command:
                    output.append(self._respond(command))
                output.append(self.PROMPT)
            elif char in "\x7f\b":
                if self._line:
                    self._line = self._line[:-1]
                    output.append("\b \b")
            elif char == "\x03":
                self._line = ""
                output.append(f"^C\r\n{self.PROMPT}")
            else:
                self._line += char
                output.append(char)
        return "".join(output)

    def _respond(self, command: str) -> str:
        name, _, rest = command.partition(" ")
        if name == "help":
            return "commands: help, version, uptime, echo <text>, reboot\r\n"
        if name == "version":
            return f"TargetHub virtual board {AGENT_VERSION}\r\n"
        if name == "uptime":
            return f"up {time.monotonic() - self.booted_at:.1f}s\r\n"
        if name == "echo":
            return f"{rest}\r\n"
        if name == "reboot":
            self.booted_at = time.monotonic()
            return "rebooting...\r\n" + self.boot_banner().rstrip(self.PROMPT)
        return f"{name}: command not found\r\n"


class SerialChannel:
    """One open serial device with a background reader feeding a bounded buffer."""

    def __init__(self, resource_id: str, session_id: str, path: str, port=None, board: VirtualBoard | None = None):
        self.resource_id = resource_id
        self.session_id = session_id
        self.path = path
        self.port = port
        self.board = board
        self._buffer = bytearray()
        self.dropped = 0
        self._cond = threading.Condition()
        self._closed = threading.Event()
        self._failure: str | None = None
        self.last_activity = time.monotonic()
        self._reader: threading.Thread | None = None
        if board is not None:
            self._append(board.boot_banner().encode("utf-8"))
        elif port is not None:
            self._reader = threading.Thread(target=self._read_loop, name=f"serial-{path}", daemon=True)
            self._reader.start()

    @property
    def simulated(self) -> bool:
        return self.board is not None

    def _append(self, data: bytes) -> None:
        if not data:
            return
        with self._cond:
            self._buffer.extend(data)
            overflow = len(self._buffer) - SERIAL_BUFFER_BYTES
            if overflow > 0:
                del self._buffer[:overflow]
                self.dropped += overflow
            self._cond.notify_all()

    @property
    def usable(self) -> bool:
        return not self._closed.is_set() and self._failure is None

    @property
    def failure(self) -> str | None:
        return self._failure

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            try:
                data = self.port.read(4096, 0.2)
            except (OSError, ValueError) as exc:
                if not self._closed.is_set():
                    self._failure = str(exc)
                    log.warning("serial read on %s failed: %s", self.path, exc)
                    self._append(
                        f"\r\n[targethub] serial disconnected: {exc}; reconnect then reopen\r\n".encode()
                    )
                return
            except Exception as exc:  # pragma: no cover - pyserial specific errors
                if not self._closed.is_set():
                    self._failure = str(exc)
                    log.warning("serial read on %s failed: %s", self.path, exc)
                    self._append(
                        b"\r\n[targethub] serial disconnected; reconnect then reopen\r\n"
                    )
                return
            self._append(data)

    def read(self, size: int, wait: float) -> tuple[bytes, int]:
        self.last_activity = time.monotonic()
        deadline = time.monotonic() + max(0.0, wait)
        with self._cond:
            while not self._buffer and not self._closed.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
            # Coalesce a burst: once data arrives, linger briefly for the rest of it.
            linger_until = min(deadline, time.monotonic() + SERIAL_COALESCE_SECONDS)
            while self._buffer and len(self._buffer) < size and not self._closed.is_set():
                before = len(self._buffer)
                remaining = linger_until - time.monotonic()
                if remaining <= 0:
                    break
                self._cond.wait(remaining)
                if len(self._buffer) == before:
                    break
            data = bytes(self._buffer[:size])
            del self._buffer[: len(data)]
            dropped, self.dropped = self.dropped, 0
            if data:
                self._cond.notify_all()
        return data, dropped

    def write(self, data: bytes) -> int:
        self.last_activity = time.monotonic()
        if self.board is not None:
            self._append(self.board.feed(data.decode("utf-8", errors="replace")).encode("utf-8"))
            return len(data)
        return self.port.write(data)

    def close(self) -> None:
        self._closed.set()
        with self._cond:
            self._cond.notify_all()
        if self.port is not None:
            try:
                self.port.close()
            except Exception as exc:  # noqa: BLE001 - best effort
                log.debug("serial close failed: %s", exc)
        if self._reader is not None:
            self._reader.join(timeout=2)


class SerialRuntime:
    """Serial channels keyed by resource; at most one session owns a device at a time."""

    def __init__(self, allowed_paths=None, idle_timeout: float = DEFAULT_SERIAL_IDLE_TIMEOUT) -> None:
        self._channels: dict[str, SerialChannel] = {}
        self._lock = threading.Lock()
        # Callable returning the set of device paths this agent may open (None: any path).
        self._allowed_paths = allowed_paths
        self.idle_timeout = idle_timeout

    @staticmethod
    def _is_simulated(operation_payload: dict) -> bool:
        resource_key = str(operation_payload.get("resource_key", ""))
        metadata = operation_payload.get("resource_metadata") or {}
        return bool(metadata.get("simulated")) or resource_key.startswith("sim://")

    @staticmethod
    def _resolve_path(operation_payload: dict) -> str:
        metadata = operation_payload.get("resource_metadata") or {}
        path = metadata.get("path")
        if isinstance(path, str) and path:
            return path
        return str(operation_payload.get("resource_key", ""))

    @staticmethod
    def _as_text(value: object) -> str:
        return value if isinstance(value, str) else str(value)

    @staticmethod
    def _read_size(params: dict) -> int:
        size = int(params.get("size", 4096))
        return max(1, min(size, MAX_SERIAL_READ_SIZE))

    def _path_allowed(self, path: str) -> bool:
        if self._allowed_paths is not None:
            return path in self._allowed_paths()
        if IS_WINDOWS:  # pragma: no cover
            return path.upper().startswith(("COM", "\\\\.\\COM"))
        return path.startswith("/dev/")

    def close_all(self) -> None:
        with self._lock:
            channels = list(self._channels.values())
            self._channels.clear()
        for channel in channels:
            channel.close()

    def reap_idle(self) -> int:
        """Close channels nobody has used for ``idle_timeout`` seconds (safety net)."""
        cutoff = time.monotonic() - self.idle_timeout
        with self._lock:
            stale = [key for key, channel in self._channels.items() if channel.last_activity < cutoff]
            channels = [self._channels.pop(key) for key in stale]
        for channel in channels:
            log.info("closing idle serial channel %s (session %s)", channel.path, channel.session_id)
            channel.close()
        return len(channels)

    def execute(self, operation_payload: dict) -> dict:
        operation = str(operation_payload.get("operation", "")).strip().lower()
        params = operation_payload.get("params") or {}
        session_id = str(operation_payload.get("session_id", ""))
        resource_id = str(operation_payload.get("resource_id", ""))
        if not session_id or not resource_id:
            return {"success": False, "message": "Operation is missing session/resource binding"}

        mode = {"mode": "simulated"} if self._is_simulated(operation_payload) else {}
        path = self._resolve_path(operation_payload)

        if operation == "open":
            return self._open(operation_payload, session_id, resource_id, path, mode)

        if operation == "close":
            with self._lock:
                channel = self._channels.get(resource_id)
                if channel is None or channel.session_id != session_id:
                    return {"success": True, "message": "Serial connection already closed", "data": {"path": path, **mode}}
                self._channels.pop(resource_id)
            channel.close()
            return {"success": True, "message": "Serial connection closed", "data": {"path": path, **mode}}

        with self._lock:
            channel = self._channels.get(resource_id)
        if channel is None or channel.session_id != session_id:
            return {"success": False, "message": "Serial connection is not open"}
        if not channel.usable:
            with self._lock:
                if self._channels.get(resource_id) is channel:
                    self._channels.pop(resource_id)
            channel.close()
            reason = channel.failure or "the device was disconnected"
            return {
                "success": False,
                "message": f"Serial connection lost ({reason}); reconnect the device and reopen the session",
            }

        if operation == "write":
            payload = self._as_text(params.get("text", "")).encode("utf-8")
            try:
                written = channel.write(payload)
            except Exception as exc:  # noqa: BLE001 - surface any transport error
                return {"success": False, "message": f"Failed to write serial data: {exc}"}
            return {"success": True, "message": "Serial data written", "data": {"bytes_written": written, "path": path, **mode}}

        if operation == "read":
            metadata = operation_payload.get("resource_metadata") or {}
            if "wait_ms" in params:
                wait = int(params.get("wait_ms") or 0) / 1000.0
            else:
                wait = float(metadata.get("timeout", 0.2))
            wait = max(0.0, min(wait, MAX_SERIAL_READ_WAIT_SECONDS))
            data, dropped = channel.read(self._read_size(params), wait)
            return {
                "success": True,
                "message": "Serial data read",
                "data": {
                    "bytes_read": len(data),
                    "data_text": data.decode("utf-8", errors="replace"),
                    "data_hex": data.hex(),
                    "dropped_bytes": dropped,
                    "path": path,
                    **mode,
                },
            }

        return {"success": False, "message": f"Unsupported serial operation '{operation}'"}

    def _open(self, payload: dict, session_id: str, resource_id: str, path: str, mode: dict) -> dict:
        with self._lock:
            existing = self._channels.get(resource_id)
            if existing is not None and existing.session_id == session_id and existing.usable:
                return {"success": True, "message": "Serial connection already open", "data": {"path": path, **mode}}
            if existing is not None:
                # The hub only dispatches for active sessions, so a different
                # owner means the previous session ended: take the port over.
                if existing.usable:
                    log.info("serial %s: session %s replaces %s", path, session_id, existing.session_id)
                else:
                    log.info("serial %s disconnected; reopening for session %s", path, session_id)
                self._channels.pop(resource_id)
        if existing is not None:
            existing.close()

        metadata = payload.get("resource_metadata") or {}
        if mode:
            channel = SerialChannel(resource_id, session_id, path, board=VirtualBoard(path))
        else:
            if not self._path_allowed(path):
                return {"success": False, "message": f"Serial path '{path}' is not allowed on this Agent"}
            try:
                baudrate = int(metadata.get("baudrate", 115200))
            except (TypeError, ValueError):
                baudrate = 115200
            if baudrate not in SUPPORTED_BAUDRATES:
                return {"success": False, "message": f"Unsupported baudrate {baudrate}"}
            try:
                port = open_serial_port(path, baudrate)
            except Exception as exc:  # noqa: BLE001 - OSError or pyserial SerialException
                return {"success": False, "message": f"Failed to open serial connection: {exc}"}
            channel = SerialChannel(resource_id, session_id, path, port=port)
        with self._lock:
            self._channels[resource_id] = channel
        return {"success": True, "message": "Serial connection opened", "data": {"path": path, **mode}}


# --------------------------------------------------------------------------- tunnel


class TcpChannel(SerialChannel):
    """One open TCP connection (SSH, Telnet, GDB remote...) with a background reader."""

    def __init__(self, resource_id: str, session_id: str, label: str, sock: socket.socket, process=None):
        self.eof = False
        self.process = process
        self._write_lock = threading.Lock()
        super().__init__(resource_id, session_id, label, port=sock)

    def _append(self, data: bytes) -> None:
        """Apply TCP backpressure instead of dropping or reordering tunnel bytes."""
        offset = 0
        with self._cond:
            while offset < len(data) and not self._closed.is_set():
                while len(self._buffer) >= SERIAL_BUFFER_BYTES and not self._closed.is_set():
                    self._cond.wait()
                if self._closed.is_set():
                    return
                room = SERIAL_BUFFER_BYTES - len(self._buffer)
                chunk = data[offset : offset + room]
                self._buffer.extend(chunk)
                offset += len(chunk)
                self._cond.notify_all()

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            try:
                data = self.port.recv(4096)
            except TimeoutError:
                continue
            except OSError:
                data = b""
            if not data:
                if not self._closed.is_set():
                    self.eof = True
                    self._closed.set()
                    with self._cond:
                        self._cond.notify_all()
                return
            self._append(data)

    def write(self, data: bytes) -> int:
        self.last_activity = time.monotonic()
        with self._write_lock:
            if self.eof:
                raise ConnectionError("the remote side closed the connection")
            self.port.sendall(data)
        return len(data)

    def close(self) -> None:
        super().close()
        process, self.process = self.process, None
        self._stop_process(process)

    @staticmethod
    def _stop_process(process) -> None:
        if process is None:
            return
        try:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:  # pragma: no cover - stubborn helper
                    process.kill()
                    process.wait(timeout=5)
        except OSError as exc:
            log.debug("tunnel helper close failed: %s", exc)


class TcpRuntime:
    """TCP tunnels to services next to the Agent, one session per resource at a time.

    The destination (host, port) and an optional helper command (for example OpenOCD or a J-Link
    GDB server) come from this Agent's local configuration only; the hub cannot choose them.
    """

    def __init__(self, idle_timeout: float = DEFAULT_SERIAL_IDLE_TIMEOUT) -> None:
        self._channels: dict[str, TcpChannel] = {}
        self._lock = threading.Lock()
        self._lifecycle_locks: dict[str, threading.Lock] = {}
        self.idle_timeout = idle_timeout

    def _lifecycle_lock(self, resource_id: str) -> threading.Lock:
        with self._lock:
            return self._lifecycle_locks.setdefault(resource_id, threading.Lock())

    def close_all(self) -> None:
        with self._lock:
            channels = list(self._channels.values())
            self._channels.clear()
        for channel in channels:
            channel.close()

    def reap_idle(self) -> int:
        cutoff = time.monotonic() - self.idle_timeout
        with self._lock:
            resource_ids = [
                key for key, channel in self._channels.items() if channel.last_activity < cutoff
            ]
        closed = 0
        for resource_id in resource_ids:
            with self._lifecycle_lock(resource_id):
                with self._lock:
                    channel = self._channels.get(resource_id)
                    if channel is None or channel.last_activity >= cutoff:
                        continue
                    self._channels.pop(resource_id)
                log.info("closing idle tunnel %s (session %s)", channel.path, channel.session_id)
                channel.close()
                closed += 1
        return closed

    @staticmethod
    def _destination(metadata: dict) -> tuple[str, int] | None:
        host = metadata.get("host", "127.0.0.1")
        try:
            port = int(metadata.get("port"))
        except (TypeError, ValueError):
            return None
        if not isinstance(host, str) or not host or not 0 < port < 65536:
            return None
        return host, port

    def execute(self, operation_payload: dict, metadata: dict) -> dict:
        operation = str(operation_payload.get("operation", "")).strip().lower()
        params = operation_payload.get("params") or {}
        session_id = str(operation_payload.get("session_id", ""))
        resource_id = str(operation_payload.get("resource_id", ""))
        if not session_id or not resource_id:
            return {"success": False, "message": "Operation is missing session/resource binding"}
        destination = self._destination(metadata)
        if destination is None:
            return {"success": False, "message": "Tunnel resource has no valid host/port on this Agent"}
        label = f"{destination[0]}:{destination[1]}"

        if operation == "open":
            return self._open(session_id, resource_id, label, destination, metadata)

        if operation == "close":
            with self._lifecycle_lock(resource_id):
                with self._lock:
                    channel = self._channels.get(resource_id)
                    if channel is None or channel.session_id != session_id:
                        return {
                            "success": True,
                            "message": "Tunnel already closed",
                            "data": {"endpoint": label},
                        }
                    self._channels.pop(resource_id)
                channel.close()
                return {"success": True, "message": "Tunnel closed", "data": {"endpoint": label}}

        with self._lock:
            channel = self._channels.get(resource_id)
        if channel is None or channel.session_id != session_id:
            return {"success": False, "message": "Tunnel is not open"}

        if operation == "write":
            try:
                payload = base64.b64decode(str(params.get("data_b64", "")), validate=True)
            except ValueError:
                return {"success": False, "message": "Tunnel write needs base64 'data_b64'"}
            if len(payload) > MAX_TUNNEL_WRITE_BYTES:
                return {"success": False, "message": "Tunnel write is too large"}
            try:
                written = channel.write(payload)
            except OSError as exc:
                return {"success": False, "message": f"Failed to write to the tunnel: {exc}"}
            return {"success": True, "message": "Tunnel data written", "data": {"bytes_written": written}}

        if operation == "read":
            wait = max(0.0, min(int(params.get("wait_ms") or 0) / 1000.0, MAX_SERIAL_READ_WAIT_SECONDS))
            size = max(1, min(int(params.get("size", 4096)), MAX_SERIAL_READ_SIZE))
            data, dropped = channel.read(size, wait)
            eof = channel.eof and not data
            return {
                "success": True,
                "message": "Tunnel data read",
                "data": {
                    "bytes_read": len(data),
                    "data_b64": base64.b64encode(data).decode("ascii"),
                    "dropped_bytes": dropped,
                    "eof": eof,
                },
            }

        return {"success": False, "message": f"Unsupported tunnel operation '{operation}'"}

    def _open(self, session_id: str, resource_id: str, label: str, destination, metadata: dict) -> dict:
        with self._lifecycle_lock(resource_id):
            with self._lock:
                existing = self._channels.get(resource_id)
                if existing is not None and existing.session_id == session_id and not existing.eof:
                    return {
                        "success": True,
                        "message": "Tunnel already open",
                        "data": {"endpoint": label},
                    }
                if existing is not None:
                    # Dispatch only happens for active sessions, so another owner (or a dead
                    # connection) means the previous session is over: take the tunnel over.
                    self._channels.pop(resource_id)
            if existing is not None:
                existing.close()

            process = None
            command = metadata.get("command")
            if command:
                if not isinstance(command, list) or not all(
                    isinstance(part, str) for part in command
                ):
                    return {"success": False, "message": "Tunnel 'command' must be a list of strings"}
                try:
                    process = subprocess.Popen(  # noqa: S603 - operator-configured command, no shell
                        command,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except OSError as exc:
                    return {
                        "success": False,
                        "message": f"Could not start the helper command: {exc}",
                    }
            try:
                start_timeout = float(metadata.get("start_timeout", DEFAULT_TUNNEL_START_TIMEOUT))
            except (TypeError, ValueError):
                start_timeout = DEFAULT_TUNNEL_START_TIMEOUT
            start_timeout = max(1.0, min(start_timeout, 60.0)) if process is not None else 5.0

            sock = None
            deadline = time.monotonic() + start_timeout
            error: Exception | None = None
            while sock is None:
                try:
                    sock = socket.create_connection(destination, timeout=min(5.0, start_timeout))
                except OSError as exc:
                    error = exc
                    if process is not None and process.poll() is not None:
                        error = RuntimeError(
                            f"helper command exited with status {process.returncode}"
                        )
                        break
                    if process is None or time.monotonic() >= deadline:
                        break
                    time.sleep(0.2)
            if sock is None:
                TcpChannel._stop_process(process)
                return {"success": False, "message": f"Could not connect to {label}: {error}"}

            try:
                sock.settimeout(0.5)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                channel = TcpChannel(resource_id, session_id, label, sock, process=process)
            except BaseException:
                sock.close()
                TcpChannel._stop_process(process)
                raise
            with self._lock:
                self._channels[resource_id] = channel
            return {"success": True, "message": "Tunnel opened", "data": {"endpoint": label}}


# --------------------------------------------------------------------------- terminals


def _terminal_auth_body(config: dict, payload: dict) -> dict:
    if _AESGCM is None or _HKDF is None or _crypto_hashes is None:
        raise _TerminalSupportMissing()
    params = payload.get("params") or {}
    envelope = params.get("auth")
    if not isinstance(envelope, dict) or set(envelope) != {
        "v",
        "nonce_b64",
        "ciphertext_b64",
    } or envelope.get("v") != "1":
        raise ValueError("SSH authentication envelope is invalid")
    try:
        nonce = base64.b64decode(str(envelope["nonce_b64"]), validate=True)
        ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
    except ValueError as exc:
        raise ValueError("SSH authentication envelope is invalid") from exc
    signing_key = _decode_config_key(str(config.get("config_signing_key", "")))
    key = _HKDF(
        algorithm=_crypto_hashes.SHA256(),
        length=32,
        salt=b"targethub-terminal-auth:v1",
        info=b"terminal-auth-key",
    ).derive(signing_key)
    protocol = str((payload.get("params") or {}).get("protocol", ""))
    aad = b"\0".join(
        (
            b"targethub-terminal-auth",
            b"1",
            str(config.get("agent_id", "")).encode(),
            str(payload.get("session_id", "")).encode(),
            str(payload.get("resource_id", "")).encode(),
            protocol.encode(),
        )
    )
    plaintext = _AESGCM(key).decrypt(nonce, ciphertext, aad)
    auth = json.loads(plaintext.decode("utf-8"))
    if not isinstance(auth, dict):
        raise ValueError("SSH authentication envelope is invalid")
    return auth


def _file_auth_body(config: dict, payload: dict) -> dict:
    if _AESGCM is None or _HKDF is None or _crypto_hashes is None:
        raise RuntimeError("File authentication support is unavailable")
    params = payload.get("params") or {}
    envelope = params.get("auth")
    if (
        not isinstance(envelope, dict)
        or set(envelope) != {"v", "nonce_b64", "ciphertext_b64"}
        or envelope.get("v") != "1"
    ):
        raise ValueError("File authentication envelope is invalid")
    try:
        nonce = base64.b64decode(str(envelope["nonce_b64"]), validate=True)
        ciphertext = base64.b64decode(str(envelope["ciphertext_b64"]), validate=True)
    except ValueError as exc:
        raise ValueError("File authentication envelope is invalid") from exc
    signing_key = _decode_config_key(str(config.get("config_signing_key", "")))
    key = _HKDF(
        algorithm=_crypto_hashes.SHA256(),
        length=32,
        salt=b"targethub-file-transfer-auth:v1",
        info=b"file-transfer-auth-key",
    ).derive(signing_key)
    protocol = str(payload.get("resource_type", ""))
    aad = b"\0".join(
        (
            b"targethub-file-transfer-auth",
            b"1",
            str(config.get("agent_id", "")).encode(),
            str(payload.get("session_id", "")).encode(),
            str(payload.get("resource_id", "")).encode(),
            protocol.encode(),
        )
    )
    plaintext = _AESGCM(key).decrypt(nonce, ciphertext, aad)
    auth = json.loads(plaintext.decode("utf-8"))
    if not isinstance(auth, dict):
        raise ValueError("File authentication envelope is invalid")
    return auth


class TerminalChannel(SerialChannel):
    def __init__(
        self,
        resource_id: str,
        session_id: str,
        label: str,
        port,
        generation: int,
    ) -> None:
        self.generation = generation
        super().__init__(resource_id, session_id, label, port=port)
        self.eof = False

    def _append_terminal(self, data: bytes) -> None:
        with self._cond:
            self._buffer.extend(data)
            overflow = len(self._buffer) - TERMINAL_BUFFER_BYTES
            if overflow > 0:
                del self._buffer[:overflow]
                self.dropped += overflow
            self._cond.notify_all()

    def close(self) -> None:
        super().close()


class SSHChannel(TerminalChannel):
    def __init__(
        self,
        resource_id: str,
        session_id: str,
        label: str,
        transport,
        channel,
        generation: int,
        awaiting_remote_login: bool = False,
    ):
        self.transport = transport
        self.channel = channel
        self.awaiting_remote_login = awaiting_remote_login
        super().__init__(resource_id, session_id, label, transport, generation)

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            try:
                if self.channel.recv_ready():
                    self._append_terminal(self.channel.recv(4096))
                    continue
                if self.channel.exit_status_ready():
                    self.eof = True
                    return
                time.sleep(0.05)
            except OSError:
                self.eof = True
                return

    def write(self, data: bytes) -> int:
        if self.eof:
            raise ConnectionError("SSH session closed")
        self.last_activity = time.monotonic()
        self.channel.sendall(data)
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        self.channel.resize_pty(width=cols, height=rows)
        self.last_activity = time.monotonic()

    def close(self) -> None:
        self._closed.set()
        with self._cond:
            self._cond.notify_all()
        self.channel.close()
        self.transport.close()
        if self._reader is not None:
            self._reader.join(timeout=2)


class TelnetChannel(TerminalChannel):
    IAC = 255
    DONT = 254
    DO = 253
    WONT = 252
    WILL = 251
    SB = 250
    SE = 240
    TERMINAL_TYPE = 24
    NAWS = 31

    def __init__(
        self,
        resource_id: str,
        session_id: str,
        label: str,
        sock: socket.socket,
        generation: int,
    ):
        self._write_lock = threading.Lock()
        self._iac_buffer = bytearray()
        self._negotiated_options: set[int] = set()
        super().__init__(resource_id, session_id, label, sock, generation)

    def _read_loop(self) -> None:
        while not self._closed.is_set():
            try:
                data = self.port.recv(4096)
                if not data:
                    self.eof = True
                    return
                output, replies = self._parse(data)
                if output:
                    self._append_terminal(output)
                if replies:
                    with self._write_lock:
                        self.port.sendall(bytes(replies))
            except TimeoutError:
                continue
            except (OSError, ValueError):
                self.eof = True
                return

    def _parse(self, data: bytes) -> tuple[bytes, bytearray]:
        self._iac_buffer.extend(data)
        if len(self._iac_buffer) > MAX_TELNET_IAC_BUFFER_BYTES:
            raise ValueError("Telnet negotiation exceeded the bounded buffer")
        output = bytearray()
        replies = bytearray()
        offset = 0
        while offset < len(self._iac_buffer):
            if self._iac_buffer[offset] != self.IAC:
                next_iac = self._iac_buffer.find(self.IAC, offset)
                end = len(self._iac_buffer) if next_iac < 0 else next_iac
                output.extend(self._iac_buffer[offset:end])
                offset = end
                continue
            if offset + 1 >= len(self._iac_buffer):
                break
            command = self._iac_buffer[offset + 1]
            if command == self.IAC:
                output.append(self.IAC)
                offset += 2
                continue
            if command in {self.WILL, self.WONT, self.DO, self.DONT}:
                if offset + 2 >= len(self._iac_buffer):
                    break
                option = self._iac_buffer[offset + 2]
                if command == self.DO:
                    accept = option in {self.TERMINAL_TYPE, self.NAWS}
                    replies.extend(bytes((self.IAC, self.WILL if accept else self.WONT, option)))
                    if accept:
                        self._negotiated_options.add(option)
                elif command == self.WILL:
                    accept = option in {1, 3}
                    replies.extend(bytes((self.IAC, self.DO if accept else self.DONT, option)))
                    if accept:
                        self._negotiated_options.add(option)
                elif command == self.DONT or command == self.WONT:
                    self._negotiated_options.discard(option)
                offset += 3
                continue
            if command == self.SB:
                end = self._iac_buffer.find(bytes((self.IAC, self.SE)), offset + 2)
                if end < 0:
                    break
                suboption = bytes(self._iac_buffer[offset + 2:end])
                if suboption == bytes((self.TERMINAL_TYPE, 1)):
                    replies.extend(
                        bytes((self.IAC, self.SB, self.TERMINAL_TYPE, 0))
                        + b"xterm-256color"
                        + bytes((self.IAC, self.SE))
                    )
                offset = end + 2
                continue
            offset += 2
        del self._iac_buffer[:offset]
        return bytes(output), replies

    def write(self, data: bytes) -> int:
        if self.eof:
            raise ConnectionError("Telnet session closed")
        escaped = data.replace(bytes((self.IAC,)), bytes((self.IAC, self.IAC)))
        self.last_activity = time.monotonic()
        with self._write_lock:
            self.port.sendall(escaped)
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        if self.NAWS in self._negotiated_options:
            with self._write_lock:
                self.port.sendall(
                    bytes((self.IAC, self.SB, self.NAWS))
                    + cols.to_bytes(2, "big")
                    + rows.to_bytes(2, "big")
                    + bytes((self.IAC, self.SE))
                )
        self.last_activity = time.monotonic()


class TerminalRuntime:
    def __init__(self, idle_timeout: float = DEFAULT_SERIAL_IDLE_TIMEOUT) -> None:
        self._channels: dict[str, TerminalChannel] = {}
        self._locks: dict[str, threading.Lock] = {}
        self._grace_timers: dict[
            str, tuple[object, threading.Timer, TerminalChannel]
        ] = {}
        self._guard = threading.Lock()
        self.idle_timeout = idle_timeout

    def _lock(self, resource_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(resource_id, threading.Lock())

    def close_all(self) -> None:
        with self._guard:
            channels = list(self._channels.values())
            self._channels.clear()
            timers = [timer for _, timer, _ in self._grace_timers.values()]
            self._grace_timers.clear()
        for timer in timers:
            timer.cancel()
        for channel in channels:
            channel.close()

    def reap_idle(self) -> int:
        cutoff = time.monotonic() - self.idle_timeout
        with self._guard:
            stale = [
                (resource_id, channel)
                for resource_id, channel in self._channels.items()
                if channel.last_activity < cutoff
            ]
        count = 0
        for resource_id, _expected in stale:
            with self._lock(resource_id):
                with self._guard:
                    channel = self._channels.get(resource_id)
                    if channel is None or channel.last_activity >= cutoff:
                        continue
                    self._channels.pop(resource_id)
                channel.close()
                count += 1
        return count

    @staticmethod
    def _destination(metadata: dict) -> tuple[str, int] | None:
        return TcpRuntime._destination(metadata)

    def execute(self, config: dict, payload: dict, metadata: dict) -> dict:
        operation = str(payload.get("operation", "")).strip().lower()
        params = payload.get("params") or {}
        session_id = str(payload.get("session_id", ""))
        resource_id = str(payload.get("resource_id", ""))
        destination = self._destination(metadata)
        if destination is None:
            return {"success": False, "message": "Terminal resource has no valid destination"}
        protocol = str(params.get("protocol") or metadata.get("protocol") or "")
        if protocol not in {"ssh", "telnet"} or metadata.get("protocol") != protocol:
            return {"success": False, "message": "Terminal protocol does not match resource policy"}
        label = f"{destination[0]}:{destination[1]}"
        if operation == "open":
            return self._open(
                config, payload, metadata, session_id, resource_id, label, destination, protocol, params
            )
        if operation == "close":
            grace_seconds = params.get("grace_seconds")
            cleanup = bool(params.get("cleanup"))
            generation = int(params.get("generation") or 0)
            if grace_seconds is not None:
                grace = max(1.0, min(float(grace_seconds), 60.0))
                with self._lock(resource_id):
                    with self._guard:
                        channel = self._channels.get(resource_id)
                    if channel is None or channel.session_id != session_id:
                        return {"success": True, "message": "Terminal already closed"}
                    if not cleanup and channel.generation != generation:
                        return {"success": True, "message": "Stale terminal close ignored"}
                    self.cancel_grace_close(resource_id)
                    token = object()
                    timer = threading.Timer(
                        grace,
                        self._grace_close,
                        args=(resource_id, session_id, token),
                    )
                    timer.daemon = True
                    with self._guard:
                        self._grace_timers[resource_id] = (token, timer, channel)
                    timer.start()
                    return {"success": True, "message": "Terminal close scheduled"}
            with self._lock(resource_id):
                with self._guard:
                    channel = self._channels.get(resource_id)
                    if channel is None or channel.session_id != session_id:
                        return {"success": True, "message": "Terminal already closed"}
                    if not cleanup and channel.generation != generation:
                        return {"success": True, "message": "Stale terminal close ignored"}
                    self._channels.pop(resource_id)
                channel.close()
            return {"success": True, "message": "Terminal closed"}
        with self._lock(resource_id):
            with self._guard:
                channel = self._channels.get(resource_id)
            if channel is None or channel.session_id != session_id:
                return {"success": False, "message": "Terminal session is not open"}
            generation = int(params.get("generation") or 0)
            if generation != channel.generation:
                return {"success": False, "message": "Stale terminal generation"}
            self.cancel_grace_close(resource_id)
            if operation == "write":
                try:
                    data = base64.b64decode(str(params.get("data_b64", "")), validate=True)
                    if len(data) > MAX_TUNNEL_WRITE_BYTES:
                        raise ValueError("payload too large")
                    written = channel.write(data)
                except (OSError, ValueError):
                    return {"success": False, "message": "Terminal write failed"}
                return {
                    "success": True,
                    "message": "Terminal data written",
                    "data": {"bytes_written": written},
                }
            if operation == "read":
                wait = max(
                    0.0,
                    min(
                        int(params.get("wait_ms") or 0) / 1000.0,
                        MAX_SERIAL_READ_WAIT_SECONDS,
                    ),
                )
                size = max(1, min(int(params.get("size", 4096)), MAX_SERIAL_READ_SIZE))
                data, dropped = channel.read(size, wait)
                return {
                    "success": True,
                    "message": "Terminal data read",
                    "data": {
                        "data_b64": base64.b64encode(data).decode(),
                        "bytes_read": len(data),
                        "dropped_bytes": dropped,
                        "eof": channel.eof and not data,
                    },
                }
            if operation == "resize":
                cols = int(params.get("cols") or 0)
                rows = int(params.get("rows") or 0)
                if not 1 <= cols <= 500 or not 1 <= rows <= 200:
                    return {
                        "success": False,
                        "message": "Terminal dimensions are out of range",
                    }
                channel.resize(cols, rows)
                return {"success": True, "message": "Terminal resized"}
            return {"success": False, "message": f"Unsupported terminal operation '{operation}'"}

    def _open(
        self, config, payload, metadata, session_id, resource_id, label, destination, protocol, params
    ):
        with self._lock(resource_id):
            with self._guard:
                existing = self._channels.get(resource_id)
            if existing is not None and existing.session_id == session_id and not existing.eof:
                generation = int(params["generation"])
                if generation < existing.generation:
                    return {
                        "success": False,
                        "message": "Stale terminal generation cannot resume",
                    }
                self.cancel_grace_close(resource_id)
                existing.generation = generation
                existing.resize(int(params["cols"]), int(params["rows"]))
                return {
                    "success": True,
                    "message": "Terminal resumed",
                    "data": {
                        "resumed": True,
                        "host_key_sha256": metadata.get("host_key_sha256"),
                        "awaiting_remote_login": bool(
                            getattr(existing, "awaiting_remote_login", False)
                        ),
                    },
                }
            if bool(params.get("resume")):
                return {"success": False, "message": "Terminal session is no longer resumable"}
            self.cancel_grace_close(resource_id)
            if existing is not None:
                with self._guard:
                    self._channels.pop(resource_id, None)
                existing.close()
            try:
                channel = (
                    self._open_ssh(config, payload, metadata, session_id, resource_id, label, destination, params)
                    if protocol == "ssh"
                    else self._open_telnet(
                        session_id,
                        resource_id,
                        label,
                        destination,
                        int(params["generation"]),
                    )
                )
                channel.resize(int(params["cols"]), int(params["rows"]))
            except Exception as exc:  # noqa: BLE001
                if isinstance(exc, _TerminalSupportMissing):
                    message = "Agent terminal support not installed; upgrade Agent"
                elif isinstance(exc, _HostKeyMismatch):
                    message = "SSH host key mismatch"
                elif isinstance(exc, _PromptLoginUnsupported):
                    message = "Target does not allow SSH prompt login; use pre-auth password or key"
                elif isinstance(exc, _SSH_AUTH_ERRORS):
                    message = "SSH authentication failed"
                else:
                    message = "Terminal connection failed"
                return {"success": False, "message": message}
            with self._guard:
                self._channels[resource_id] = channel
            return {
                "success": True,
                "message": "Terminal opened",
                "data": {
                    "resumed": False,
                    "host_key_sha256": metadata.get("host_key_sha256"),
                    "awaiting_remote_login": bool(
                        getattr(channel, "awaiting_remote_login", False)
                    ),
                },
            }

    def cancel_grace_close(self, resource_id: str) -> None:
        with self._guard:
            scheduled = self._grace_timers.pop(resource_id, None)
        if scheduled is not None:
            _, timer, _ = scheduled
            timer.cancel()

    def _grace_close(self, resource_id: str, session_id: str, token: object) -> None:
        with self._lock(resource_id):
            with self._guard:
                scheduled = self._grace_timers.get(resource_id)
                if scheduled is None or scheduled[0] is not token:
                    return
                expected = scheduled[2]
                self._grace_timers.pop(resource_id)
                channel = self._channels.get(resource_id)
                if (
                    channel is None
                    or channel is not expected
                    or channel.session_id != session_id
                ):
                    return
                self._channels.pop(resource_id)
            channel.close()

    @staticmethod
    def _open_telnet(
        session_id, resource_id, label, destination, generation
    ) -> TelnetChannel:
        sock = socket.create_connection(destination, timeout=TERMINAL_CONNECT_TIMEOUT)
        sock.settimeout(0.5)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        return TelnetChannel(resource_id, session_id, label, sock, generation)

    @staticmethod
    def _open_ssh(config, payload, metadata, session_id, resource_id, label, destination, params):
        expected = metadata.get("host_key_sha256")
        if not _valid_host_key(expected):
            raise _HostKeyMismatch()
        expected = _normalize_host_key(expected)
        if _paramiko is None:
            raise _TerminalSupportMissing()
        sock = socket.create_connection(destination, timeout=TERMINAL_CONNECT_TIMEOUT)
        transport = _paramiko.Transport(sock)
        auth = {}
        try:
            transport.start_client(timeout=TERMINAL_CONNECT_TIMEOUT)
            server_key = transport.get_remote_server_key()
            actual = "SHA256:" + base64.urlsafe_b64encode(
                hashlib.sha256(server_key.asbytes()).digest()
            ).rstrip(b"=").decode()
            if not hmac.compare_digest(actual, expected):
                raise _HostKeyMismatch()
            auth_mode = str(params.get("auth_mode") or "preauth")
            auth = _terminal_auth_body(config, payload)
            (payload.get("params") or {}).pop("auth", None)
            username = str(auth.get("username", ""))
            if not username:
                raise ValueError("invalid auth")
            if auth.get("method") == "password":
                password = str(auth.pop("password"))
                auth.clear()
                transport.auth_password(username, password)
                password = ""
            elif auth.get("method") == "private_key":
                private_key = str(auth.pop("private_key"))
                passphrase = str(auth.pop("passphrase", ""))
                auth.clear()
                key = TerminalRuntime._parse_private_key(
                    private_key, passphrase or None
                )
                private_key = ""
                passphrase = ""
                transport.auth_publickey(username, key)
            elif auth.get("method") == "prompt" and auth_mode == "prompt":
                try:
                    transport.auth_none(username)
                except Exception as exc:  # noqa: BLE001
                    bad_auth_type = getattr(_paramiko, "BadAuthenticationType", None)
                    if bad_auth_type is not None and isinstance(exc, bad_auth_type):
                        raise _PromptLoginUnsupported() from exc
                    raise
            else:
                raise ValueError("invalid auth")
            channel = transport.open_session(timeout=TERMINAL_CONNECT_TIMEOUT)
            channel.get_pty(
                term="xterm-256color", width=int(params["cols"]), height=int(params["rows"])
            )
            channel.invoke_shell()
            channel.setblocking(False)
            return SSHChannel(
                resource_id,
                session_id,
                label,
                transport,
                channel,
                int(params["generation"]),
                awaiting_remote_login=bool(auth.get("method") == "prompt"),
            )
        except BaseException:
            transport.close()
            raise
        finally:
            auth.clear()

    @staticmethod
    def _parse_private_key(value: str, passphrase: str | None):
        source = io.StringIO(value)
        errors = []
        for key_type in (
            getattr(_paramiko, "RSAKey", None),
            getattr(_paramiko, "ECDSAKey", None),
            getattr(_paramiko, "Ed25519Key", None),
            getattr(_paramiko, "DSSKey", None),
        ):
            if key_type is None:
                continue
            try:
                source.seek(0)
                return key_type.from_private_key(source, password=passphrase)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)
        raise ValueError("invalid private key")


class _HostKeyMismatch(Exception):
    pass


class _TerminalSupportMissing(Exception):
    pass


class _PromptLoginUnsupported(Exception):
    pass


_SSH_AUTH_ERRORS = (
    ValueError,
    KeyError,
    _paramiko.AuthenticationException if _paramiko is not None else ValueError,
)


# --------------------------------------------------------------------------- power


class SysfsGpio:
    """GPIO output lines through the (deprecated but universal) sysfs interface."""

    def __init__(self, base: str) -> None:
        self.base = Path(base)

    def _line_dir(self, line: int) -> Path:
        return self.base / f"gpio{line}"

    def write(self, line: int, level: int) -> None:
        line_dir = self._line_dir(line)
        if not line_dir.exists():
            (self.base / "export").write_text(str(line), encoding="utf-8")
        direction_path = line_dir / "direction"
        if _read_sysfs_text(direction_path) != "out":
            # "high"/"low" set the direction and initial level together, avoiding a glitch.
            direction_path.write_text("high" if level else "low", encoding="utf-8")
        (line_dir / "value").write_text("1" if level else "0", encoding="utf-8")

    def read(self, line: int) -> int:
        return int(_read_sysfs_text(self._line_dir(line) / "value") or 0)


class GpiodCli:
    """GPIO output lines held by a long-running libgpiod `gpioset` process per line."""

    def __init__(self, chip: str, version: int) -> None:
        self.chip = chip
        self.version = version
        self._procs: dict[int, subprocess.Popen] = {}
        self._levels: dict[int, int] = {}

    def _command(self, line: int, level: int) -> list[str]:
        command = ["gpioset", "--mode=signal"]
        if self.version != 1:
            command.extend(["--chip", self.chip])
        else:
            command.append(self.chip)
        command.append(f"{line}={level}")
        return command

    def write(self, line: int, level: int) -> None:
        self._release(line)
        executable = shutil.which("gpioset")
        if executable is None:
            raise OSError("gpioset is not installed or not executable; install libgpiod tools")
        process = subprocess.Popen(
            [executable, *self._command(line, level)[1:]],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.1)
        if process.poll() is not None:
            diagnostic = (process.stderr.read() if process.stderr is not None else "").strip()
            process.wait()
            if process.stderr is not None:
                process.stderr.close()
            detail = " ".join(diagnostic.split())[:500]
            suffix = f": {detail}" if detail else ""
            raise OSError(
                f"gpioset exited before it could hold {self.chip} line {line}{suffix}"
            )
        self._procs[line] = process
        self._levels[line] = level

    def read(self, line: int) -> int:
        process = self._procs.get(line)
        if process is not None and process.poll() is not None:
            raise OSError(
                f"gpioset no longer holds {self.chip} line {line}; inspect gpio ownership and pin mapping"
            )
        return self._levels.get(line, 0)

    def _release(self, line: int) -> None:
        proc = self._procs.pop(line, None)
        if proc is not None:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
            if proc.stderr is not None:
                proc.stderr.close()
            self._levels.pop(line, None)

    def close_all(self) -> None:
        for line in list(self._procs):
            self._release(line)


DD_MAC_PATTERN = re.compile(r"^[0-9A-Fa-f]{2}([:-]?[0-9A-Fa-f]{2}){5}$")
DD_ENV_NAME_PATTERN = re.compile(r"^[A-Z_][A-Z0-9_]{0,127}$")


def _dd_number(
    value,
    name: str,
    minimum: float,
    maximum: float,
    default: float,
) -> float:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(f"DD power '{name}' must be a number")
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"DD power '{name}' must be a number") from exc
    if not minimum <= parsed <= maximum:
        raise ValueError(f"DD power '{name}' must be between {minimum} and {maximum}")
    return parsed


def _dd_integer(value, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"DD power '{name}' must be an integer")
    try:
        parsed = int(str(value).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"DD power '{name}' must be an integer") from exc
    if parsed < 1:
        raise ValueError(f"DD power '{name}' must be >= 1")
    return parsed


class DDRedirectError(Exception):
    """DD attempted to redirect a credentialed control or status request."""


class _DDNoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise DDRedirectError(f"DD server returned redirect {code}; redirects are disabled")


class DDPowerClient:
    """Client for the DD Endpoint Control REST API (relay endpoints over MQTT).

    A control request returns 202 once the command is *published*; the
    device confirms asynchronously, so state changes are confirmed by polling
    the status endpoint until ``current_state`` matches.
    """

    def __init__(self, metadata: dict) -> None:
        if "api_key" in metadata:
            raise ValueError(
                "Do not store the DD API key in Agent metadata; use 'api_key_env'"
            )
        self.base_url = str(metadata.get("base_url", "")).strip().rstrip("/")
        parsed = urllib.parse.urlparse(self.base_url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.netloc
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("DD power requires 'base_url' like http://dd-server:5003")
        self.hub_mac = str(metadata.get("hub_mac", "")).strip().upper()
        if not DD_MAC_PATTERN.fullmatch(self.hub_mac):
            raise ValueError("DD power 'hub_mac' must be a MAC address")
        self.node_id = _dd_integer(metadata["node_id"], "node_id")
        self.endpoint = _dd_integer(metadata["endpoint"], "endpoint")
        key_env = metadata.get("api_key_env")
        self.api_key_env = str(key_env).strip() if key_env else ""
        if self.api_key_env and not DD_ENV_NAME_PATTERN.fullmatch(self.api_key_env):
            raise ValueError("DD power 'api_key_env' must be an environment variable name")
        self.api_key = os.environ.get(self.api_key_env, "") if self.api_key_env else ""
        if self.api_key_env and not self.api_key:
            raise ValueError(
                f"DD API key environment variable '{self.api_key_env}' is not set on the Agent"
            )
        allow_insecure_http = metadata.get("allow_insecure_http", False)
        if not isinstance(allow_insecure_http, bool):
            raise ValueError("DD power 'allow_insecure_http' must be a boolean")
        if (
            parsed.scheme == "http"
            and self.api_key_env
            and not allow_insecure_http
        ):
            raise ValueError(
                "DD power requires HTTPS when using an API key; set "
                "'allow_insecure_http' only on a trusted closed lab network"
            )
        self.timeout = _dd_number(
            metadata.get("timeout_seconds", metadata.get("timeout")),
            "timeout_seconds",
            1,
            60,
            10,
        )
        self.confirm_timeout = _dd_number(
            metadata.get("confirm_timeout_seconds", metadata.get("confirm_timeout")),
            "confirm_timeout_seconds",
            0,
            120,
            10,
        )
        self.cycle_delay = _dd_number(
            metadata.get("cycle_delay_seconds", metadata.get("cycle_delay")),
            "cycle_delay_seconds",
            0.5,
            120,
            3,
        )
        self.poll_interval = _dd_number(
            metadata.get("poll_interval_seconds"),
            "poll_interval_seconds",
            0.05,
            5,
            0.5,
        )
        tls_skip_verify = metadata.get("tls_skip_verify", False)
        if not isinstance(tls_skip_verify, bool):
            raise ValueError("DD power 'tls_skip_verify' must be a boolean")
        self.ssl_context = (
            ssl._create_unverified_context()  # noqa: S323 - explicit opt-out
            if tls_skip_verify and self.base_url.startswith("https://")
            else _ssl_context
        )

    def _call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        headers = {"Accept": "application/json"}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(
            _DDNoRedirect(),
            urllib.request.HTTPSHandler(context=self.ssl_context),
        )
        try:
            with opener.open(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
                payload = json.loads(raw) if raw else {}
                if not isinstance(payload, dict):
                    raise ValueError("response body must be a JSON object")
                return response.status, payload
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {"message": raw[:200]}
            return exc.code, payload if isinstance(payload, dict) else {}

    @staticmethod
    def _error(status: int, payload: dict) -> str:
        reason = {
            400: "DD rejected the request (check hub_mac/node_id/endpoint)",
            401: "DD API key missing or rejected",
            404: "DD node or endpoint not found",
            423: "DD hub is under emergency lock; control is blocked",
            500: "DD failed to publish the command",
        }.get(status, f"DD returned HTTP {status}")
        detail = payload.get("message") or payload.get("error")
        return f"{reason}: {detail}" if detail else reason

    def _status_path(self) -> str:
        mac = urllib.parse.quote(self.hub_mac, safe="")
        return f"/api/hubs/{mac}/nodes/{self.node_id}/endpoints/{self.endpoint}"

    @staticmethod
    def _call_error(exc: Exception) -> str:
        if isinstance(exc, DDRedirectError):
            return str(exc)
        if isinstance(exc, (urllib.error.URLError, OSError)):
            return f"DD server is unreachable: {getattr(exc, 'reason', exc)}"
        if isinstance(exc, ValueError):
            return f"DD server returned a malformed response: {exc}"
        raise exc

    def status(self) -> dict:
        try:
            status, payload = self._call("GET", self._status_path())
            endpoint = payload.get("endpoint")
            node = payload.get("node")
            if status == 200:
                if not isinstance(endpoint, dict) or not isinstance(node, dict):
                    raise ValueError("status response must contain 'endpoint' and 'node' objects")
                state = str(endpoint.get("current_state", "")).strip().lower()
                if state not in {"on", "off"}:
                    raise ValueError("status response has an invalid 'endpoint.current_state'")
                if not isinstance(node.get("is_connected"), bool):
                    raise ValueError("status response has an invalid 'node.is_connected'")
        except Exception as exc:  # noqa: BLE001 - mapped to a user-facing result
            return {"success": False, "message": self._call_error(exc)}
        if status != 200:
            return {"success": False, "message": self._error(status, payload)}
        return {
            "success": True,
            "message": "Power status",
            "data": {
                "state": state,
                "updated_at": endpoint.get("updated_at"),
                "endpoint_name": endpoint.get("endpoint_name"),
                "node_connected": node.get("is_connected"),
                "emergency_active": bool(payload.get("emergency_active")),
            },
        }

    def set_state(self, on: bool) -> dict:
        wanted = "ON" if on else "OFF"
        body = {"hub_mac": self.hub_mac, "node_id": self.node_id, "endpoint": self.endpoint, "state": wanted}
        try:
            status, payload = self._call("POST", "/api/endpoints/control", body)
        except Exception as exc:  # noqa: BLE001 - mapped to a user-facing result
            return {"success": False, "message": self._call_error(exc)}
        if status not in (200, 202):
            return {"success": False, "message": self._error(status, payload)}
        if payload.get("emergency_active"):
            return {
                "success": False,
                "message": "DD hub is under emergency lock; control is blocked",
            }
        deadline = time.monotonic() + self.confirm_timeout
        last = None
        confirmation_error = ""
        while True:
            current = self.status()
            if current.get("success"):
                last = current["data"]
                if (
                    last["state"] == wanted.lower()
                    and last.get("node_connected") is True
                ):
                    return {"success": True, "message": f"Power {wanted.lower()} confirmed", "data": {**last, "confirmed": True}}
            elif not confirmation_error:
                confirmation_error = str(current.get("message") or "status polling failed")
            if time.monotonic() >= deadline:
                break
            time.sleep(self.poll_interval)
        if confirmation_error:
            return {
                "success": True,
                "message": (
                    f"Power {wanted.lower()} accepted; device confirmation failed: "
                    f"{confirmation_error}"
                ),
                "data": {
                    **(last or {}),
                    "state": (last or {}).get("state", "unknown"),
                    "confirmed": False,
                    "requested": wanted.lower(),
                    "confirmation_error": confirmation_error,
                },
            }
        return {
            "success": True,
            "message": f"Power {wanted.lower()} accepted; device has not confirmed yet",
            "data": {**(last or {}), "state": (last or {}).get("state", "unknown"), "confirmed": False, "requested": wanted.lower()},
        }

    def execute(self, operation: str) -> dict:
        if operation == "status":
            return self.status()
        if operation in {"on", "off"}:
            return self.set_state(operation == "on")
        if operation in {"cycle", "reset"}:
            off = self.set_state(False)
            if not off["success"]:
                return off
            if not off.get("data", {}).get("confirmed"):
                return {
                    "success": False,
                    "message": f"Power {operation} aborted because OFF was not confirmed; ON was not sent",
                    "data": {**off.get("data", {}), "confirmed": False, "requested": "off"},
                }
            time.sleep(self.cycle_delay)
            on = self.set_state(True)
            if on["success"]:
                on["message"] = f"Power {operation} complete" + ("" if on["data"].get("confirmed") else " (on not yet confirmed)")
            return on
        return {"success": False, "message": f"Unsupported power operation '{operation}'"}


class PowerRuntime:
    """Relay/reset-line control for resources defined in the local Agent config."""

    def __init__(self) -> None:
        self._gpiod: dict[tuple[str, int], GpiodCli] = {}

    def close_all(self) -> None:
        for gpio in self._gpiod.values():
            gpio.close_all()

    def _backend(self, metadata: dict):
        backend = str(metadata.get("backend", "sysfs"))
        if backend == "sysfs":
            return SysfsGpio(str(metadata.get("gpio_base", DEFAULT_GPIO_BASE)))
        if backend == "gpiod":
            chip = str(metadata.get("chip", "gpiochip0"))
            version = int(metadata.get("gpiod_version", 2))
            return self._gpiod.setdefault((chip, version), GpiodCli(chip, version))
        raise ValueError(f"Unsupported GPIO backend '{backend}'")

    @staticmethod
    def _pulse_seconds(metadata: dict) -> float:
        return max(0.05, min(float(metadata.get("pulse_seconds", 0.5)), 10.0))

    def execute(self, operation: str, metadata: dict) -> dict:
        if str(metadata.get("backend", "")) == "dd":
            try:
                return DDPowerClient(metadata).execute(operation)
            except (KeyError, TypeError, ValueError) as exc:
                return {"success": False, "message": f"Invalid DD power configuration: {exc}"}
        if IS_WINDOWS:  # pragma: no cover
            return {"success": False, "message": "GPIO power is only supported on Linux agents"}
        try:
            gpio = self._backend(metadata)
            line = int(metadata["line"])
        except (KeyError, TypeError, ValueError) as exc:
            return {"success": False, "message": f"Invalid power resource configuration: {exc}"}
        active_low = bool(metadata.get("active_low", False))

        def level_for(on: bool) -> int:
            return 0 if on == active_low else 1

        try:
            if operation == "status":
                is_on = (gpio.read(line) == 1) != active_low
                return {"success": True, "message": "Power status", "data": {"state": "on" if is_on else "off"}}
            if operation in {"on", "off"}:
                gpio.write(line, level_for(operation == "on"))
                return {"success": True, "message": f"Power {operation}", "data": {"state": operation}}
            if operation in {"reset", "cycle"}:
                pulse = self._pulse_seconds(metadata)
                is_reset_line = metadata.get("kind") == "reset_line"
                gpio.write(line, level_for(is_reset_line))
                time.sleep(pulse)
                gpio.write(line, level_for(not is_reset_line))
                final_state = "off" if is_reset_line else "on"
                return {"success": True, "message": f"Power {operation} complete", "data": {"state": final_state}}
        except (OSError, subprocess.SubprocessError) as exc:
            return {"success": False, "message": f"GPIO operation failed: {exc}"}
        return {"success": False, "message": f"Unsupported power operation '{operation}'"}


# --------------------------------------------------------------------------- deploy


class DeployRuntime:
    """Download a checksummed artifact and hand it to an operator-configured command."""

    def __init__(self) -> None:
        self._last: dict = {}

    @staticmethod
    def _download(url: str, destination: Path, allow_http: bool) -> str:
        scheme = urllib.parse.urlparse(url).scheme
        if scheme != "https" and not (scheme == "http" and allow_http):
            raise ValueError("Artifact URL must use https")
        digest = hashlib.sha256()
        size = 0
        with urllib.request.urlopen(url, timeout=DEFAULT_REQUEST_TIMEOUT, context=_ssl_context) as response:
            with destination.open("wb") as handle:
                while True:
                    chunk = response.read(65536)
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > MAX_ARTIFACT_BYTES:
                        raise ValueError("Artifact exceeds the maximum allowed size")
                    digest.update(chunk)
                    handle.write(chunk)
        return digest.hexdigest()

    def execute(self, operation: str, params: dict, metadata: dict) -> dict:
        if operation == "status":
            return {"success": True, "message": "Last deployment", "data": dict(self._last) or {"status": "none"}}
        if operation != "deploy":
            return {"success": False, "message": f"Unsupported deploy operation '{operation}'"}

        command = metadata.get("command")
        if not isinstance(command, list) or not command or not all(isinstance(part, str) for part in command):
            return {"success": False, "message": "Deploy resource has no command configured on this Agent"}
        executable = shutil.which(command[0])
        if executable is None:
            return {
                "success": False,
                "message": (
                    f"Deploy command '{command[0]}' is not installed or executable on this Agent"
                ),
            }
        command = [executable, *command[1:]]
        url = str(params.get("url", ""))
        expected = str(params.get("sha256", "")).lower()
        timeout = max(5, min(int(metadata.get("timeout", DEFAULT_DEPLOY_TIMEOUT)), 3600))

        with tempfile.TemporaryDirectory(prefix="targethub-deploy-") as workdir:
            artifact = Path(workdir) / "artifact.bin"
            try:
                actual = self._download(url, artifact, bool(metadata.get("allow_http")))
            except (OSError, ValueError, urllib.error.URLError) as exc:
                return {"success": False, "message": f"Artifact download failed: {exc}"}
            if actual != expected:
                return {"success": False, "message": "Artifact sha256 mismatch; refusing to deploy"}
            args = [part.replace("{artifact}", str(artifact)) for part in command]
            try:
                completed = subprocess.run(
                    args, cwd=workdir, capture_output=True, text=True, timeout=timeout, check=False
                )
            except (OSError, subprocess.SubprocessError) as exc:
                return {"success": False, "message": f"Deploy command failed to run: {exc}"}

        output = (completed.stdout + completed.stderr)[-2000:]
        self._last = {"status": "ok" if completed.returncode == 0 else "failed", "sha256": actual}
        return {
            "success": completed.returncode == 0,
            "message": "Deployment complete" if completed.returncode == 0 else f"Deploy command exited {completed.returncode}",
            "data": {**self._last, "returncode": completed.returncode, "output": output},
        }


# --------------------------------------------------------------------------- dispatch


def _validate_file_path(path: object) -> str:
    if (
        not isinstance(path, str)
        or not path.startswith("/")
        or len(path) > 4096
        or "\0" in path
        or "\\" in path
        or (path != "/" and (path.endswith("/") or "//" in path))
        or any(part in {".", ".."} for part in path.split("/")[1:] if part)
    ):
        raise ValueError("File path is invalid")
    return path


def _remote_file_path(root: object, path: object) -> str:
    safe_root = _validate_file_path(root)
    safe_path = _validate_file_path(path)
    remote = posixpath.normpath(posixpath.join(safe_root, safe_path.lstrip("/")))
    if safe_root == "/":
        if not remote.startswith("/"):
            raise ValueError("File path escapes the configured root")
        return remote
    if remote != safe_root and not remote.startswith(safe_root + "/"):
        raise ValueError("File path escapes the configured root")
    return remote


def _transfer_opener(config: dict, url: str):
    parsed = urllib.parse.urlsplit(url)
    hub = urllib.parse.urlsplit(str(config.get("targethub_url", "")))
    if (
        parsed.scheme != "https"
        or hub.scheme != "https"
        or parsed.netloc != hub.netloc
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise ValueError("Transfer callback requires the configured HTTPS TargetHub")
    handlers = [
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=_ssl_context),
    ]
    return urllib.request.build_opener(*handlers)


def _transfer_request(
    config: dict, url: str, *, method: str, data=None, content_type: str | None = None
):
    headers = {
        "Authorization": f"Bearer {config['credential']}",
        "User-Agent": f"targethub-agent/{AGENT_VERSION}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        return _transfer_opener(config, url).open(request, timeout=DEFAULT_REQUEST_TIMEOUT)
    except urllib.error.HTTPError as exc:
        exc.read()
        raise RuntimeError(f"TargetHub transfer request failed ({exc.code})") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Unable to reach TargetHub transfer endpoint: {exc.reason}") from exc


def _reserve_download_sink(config: dict, url: str, size_bytes: int) -> None:
    if size_bytes < 0 or size_bytes > MAX_FILE_TRANSFER_BYTES:
        raise ValueError("Remote file size is outside the transfer limit")
    body = json.dumps({"size_bytes": size_bytes}).encode()
    with _transfer_request(
        config, url, method="POST", data=body, content_type="application/json"
    ) as response:
        response.read()


class _StreamingSink:
    def __init__(self, config: dict, url: str, size_bytes: int) -> None:
        parsed = urllib.parse.urlsplit(url)
        hub = urllib.parse.urlsplit(str(config.get("targethub_url", "")))
        if (
            parsed.scheme != "https"
            or hub.scheme != "https"
            or parsed.netloc != hub.netloc
            or parsed.username is not None
            or parsed.password is not None
        ):
            raise ValueError("Transfer callback requires the configured HTTPS TargetHub")
        port = parsed.port or 443
        self.connection = http.client.HTTPSConnection(
            parsed.hostname, port, context=_ssl_context, timeout=DEFAULT_REQUEST_TIMEOUT
        )
        self.connection.putrequest(
            "PUT", urllib.parse.urlunsplit(("", "", parsed.path, parsed.query, ""))
        )
        self.connection.putheader("Authorization", f"Bearer {config['credential']}")
        self.connection.putheader("Content-Type", "application/octet-stream")
        self.connection.putheader("Content-Length", str(size_bytes))
        self.connection.putheader("User-Agent", f"targethub-agent/{AGENT_VERSION}")
        self.connection.endheaders()
        self.finished = False
        self.size_bytes = size_bytes
        self.sent_bytes = 0

    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc, _traceback):
        self.connection.close()

    def write(self, chunk: bytes) -> int:
        if not chunk:
            return 0
        if self.sent_bytes + len(chunk) > self.size_bytes:
            raise ValueError("Transfer sink write exceeds the reserved size")
        self.connection.send(chunk)
        self.sent_bytes += len(chunk)
        return len(chunk)

    def finish(self) -> dict:
        if self.finished:
            raise RuntimeError("Transfer sink is already finished")
        if self.sent_bytes != self.size_bytes:
            raise ValueError("Transfer sink write is shorter than the reserved size")
        self.finished = True
        response = self.connection.getresponse()
        body = response.read()
        if response.status // 100 != 2:
            raise RuntimeError(f"TargetHub transfer sink failed ({response.status})")
        return json.loads(body.decode() or "{}")


class _HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.size = 0
        self.digest = hashlib.sha256()

    def read(self, size=-1):
        chunk = self.stream.read(min(size, FILE_TRANSFER_CHUNK_BYTES) if size > 0 else FILE_TRANSFER_CHUNK_BYTES)
        if chunk:
            self.size += len(chunk)
            if self.size > MAX_FILE_TRANSFER_BYTES:
                raise ValueError("Transfer exceeds the Agent file limit")
            self.digest.update(chunk)
        return chunk

    def hexdigest(self) -> str:
        return self.digest.hexdigest()


class _FtpChannel:
    def __init__(
        self,
        session_id: str,
        client: ftplib.FTP,
        destination: tuple[str, int, int, int, str],
    ) -> None:
        self.session_id = session_id
        self.client = client
        self.destination = destination
        self.root = destination[4]
        self.last_used = time.monotonic()

    def close(self) -> None:
        try:
            self.client.quit()
        except Exception:  # noqa: BLE001 - close must always release sockets
            try:
                self.client.close()
            except Exception:  # noqa: BLE001 - already closed
                pass


class FtpRuntime:
    """Passive-only FTP runtime. It is intentionally independent of SFTP."""

    def __init__(self, idle_timeout: float = FILE_TRANSFER_IDLE_TIMEOUT) -> None:
        self.idle_timeout = idle_timeout
        self._channels: dict[str, _FtpChannel] = {}
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _lock(self, resource_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(resource_id, threading.Lock())

    @staticmethod
    def _destination(metadata: dict) -> tuple[str, int, int, int, str]:
        try:
            _validate_transfer_destination(metadata, "ftp")
            return (
                metadata["host"],
                int(metadata["port"]),
                int(metadata["passive_port_min"]),
                int(metadata["passive_port_max"]),
                str(metadata["root"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("FTP resource metadata is invalid") from exc

    def _open(self, config: dict, payload: dict, metadata: dict) -> dict:
        if config.get("allow_ftp_plaintext_insecure") is not True:
            return {
                "success": False,
                "message": "Agent-managed FTP requires explicit allow_ftp_plaintext_insecure",
            }
        session_id = str(payload.get("session_id", ""))
        resource_id = str(payload.get("resource_id", ""))
        if not session_id or not resource_id:
            return {"success": False, "message": "FTP operation lacks session binding"}
        existing = self._channels.get(resource_id)
        if existing is not None and existing.session_id == session_id:
            existing.last_used = time.monotonic()
            return {"success": True, "message": "FTP connection already open", "data": {"root": "/"}}
        if existing is not None:
            self._channels.pop(resource_id)
            existing.close()
        destination = self._destination(metadata)
        host, port, passive_min, passive_max, root = destination
        auth = _file_auth_body(config, payload)
        (payload.get("params") or {}).pop("auth", None)
        client = ftplib.FTP()
        client.connect(host, port, timeout=15)
        client.set_pasv(True)
        control_host = client.sock.getpeername()[0]
        original_makepasv = client.makepasv

        def bounded_pasv():
            data_host, data_port = original_makepasv()
            if data_host != control_host:
                raise OSError("FTP passive endpoint host changed")
            if not passive_min <= data_port <= passive_max:
                raise OSError("FTP passive endpoint is outside the allowlisted range")
            return data_host, data_port

        client.makepasv = bounded_pasv
        try:
            client.login(str(auth["username"]), str(auth.pop("password")))
            auth.clear()
            client.cwd(root)
            self._channels[resource_id] = _FtpChannel(session_id, client, destination)
        except Exception:
            auth.clear()
            client.close()
            raise
        return {"success": True, "message": "FTP connection opened", "data": {"root": "/"}}

    def _close(self, resource_id: str, session_id: str) -> dict:
        channel = self._channels.get(resource_id)
        if channel is None or channel.session_id != session_id:
            return {"success": True, "message": "FTP connection already closed"}
        self._channels.pop(resource_id)
        channel.close()
        return {"success": True, "message": "FTP connection closed"}

    def execute(self, config: dict, payload: dict, metadata: dict) -> dict:
        operation = str(payload.get("operation", "")).strip().lower()
        resource_id = str(payload.get("resource_id", ""))
        session_id = str(payload.get("session_id", ""))
        with self._lock(resource_id):
            if operation == "open":
                return self._open(config, payload, metadata)
            if operation == "close":
                return self._close(resource_id, session_id)
            channel = self._channels.get(resource_id)
            if channel is None or channel.session_id != session_id:
                return {"success": False, "message": "FTP connection is not open"}
            if self._destination(metadata) != channel.destination:
                self._channels.pop(resource_id, None)
                channel.close()
                return {"success": False, "message": "FTP resource changed; reconnect required"}
            channel.last_used = time.monotonic()
            params = payload.get("params") or {}
            try:
                if operation == "list":
                    return self._list(channel, str(params.get("path", "/")))
                if operation == "upload":
                    return self._upload(config, channel, params)
                if operation == "download":
                    return self._download(config, channel, params)
            except (OSError, ftplib.Error, RuntimeError, ValueError) as exc:
                self._channels.pop(resource_id, None)
                channel.close()
                return {"success": False, "message": f"FTP operation failed: {exc.__class__.__name__}"}
        return {"success": False, "message": f"Unsupported FTP operation '{operation}'"}

    @staticmethod
    def _list(channel: _FtpChannel, requested: str) -> dict:
        remote = _remote_file_path(channel.root, requested)
        entries = []
        try:
            listing = channel.client.mlsd(remote)
            for name, facts in listing:
                if len(entries) >= 1000:
                    return {"success": True, "message": "FTP listing truncated", "data": {"entries": entries, "truncated": True}}
                if name in {"", ".", ".."} or "/" in name or "\\" in name:
                    continue
                entries.append(
                    {
                        "name": name,
                        "path": posixpath.join(requested, name).replace("//", "/"),
                        "kind": "directory" if facts.get("type") in {"dir", "cdir"} else "file",
                        "size_bytes": int(facts["size"]) if facts.get("size", "").isdigit() else None,
                        "modified_at": None,
                    }
                )
        except (ftplib.error_perm, AttributeError):
            for name in channel.client.nlst(remote)[:1001]:
                base = posixpath.basename(name)
                if not base or base in {".", ".."}:
                    continue
                entries.append(
                    {
                        "name": base,
                        "path": posixpath.join(requested, base).replace("//", "/"),
                        "kind": "file",
                        "size_bytes": None,
                        "modified_at": None,
                    }
                )
        return {"success": True, "message": "FTP directory listed", "data": {"entries": entries[:1000], "truncated": len(entries) > 1000}}

    @staticmethod
    def _upload(config: dict, channel: _FtpChannel, params: dict) -> dict:
        remote = _remote_file_path(channel.root, params.get("path"))
        expected = int(params.get("size_bytes"))
        checksum = str(params.get("sha256", "")).lower()
        with _transfer_request(config, str(params.get("source_url")), method="GET") as response:
            reader = _HashingReader(response)
            channel.client.storbinary(
                f"STOR {remote}",
                reader,
                blocksize=FILE_TRANSFER_CHUNK_BYTES,
            )
        if reader.size != expected or reader.hexdigest() != checksum:
            raise ValueError("FTP upload checksum or length mismatch")
        return {
            "success": True,
            "message": "FTP upload completed",
            "data": {"path": str(params.get("path")), "bytes": reader.size, "sha256": reader.hexdigest()},
        }

    @staticmethod
    def _download(config: dict, channel: _FtpChannel, params: dict) -> dict:
        remote = _remote_file_path(channel.root, params.get("path"))
        size = channel.client.size(remote)
        if not isinstance(size, int):
            raise ValueError("FTP server did not provide a bounded remote size")
        _reserve_download_sink(config, str(params.get("sink_url")), size)
        digest = hashlib.sha256()
        actual = 0
        with _StreamingSink(config, str(params.get("sink_url")), size) as sink:
            def receive(chunk: bytes) -> None:
                nonlocal actual
                actual += len(chunk)
                if actual > MAX_FILE_TRANSFER_BYTES:
                    raise ValueError("FTP download exceeds the Agent limit")
                digest.update(chunk)
                sink.write(chunk)

            channel.client.retrbinary(
                f"RETR {remote}", receive, blocksize=FILE_TRANSFER_CHUNK_BYTES
            )
            if actual != size:
                raise ValueError("FTP download length changed")
            sink_result = sink.finish()
        if sink_result.get("sha256") != digest.hexdigest():
            raise ValueError("FTP download sink checksum mismatch")
        return {
            "success": True,
            "message": "FTP download completed",
            "data": {"path": str(params.get("path")), "bytes": size, "sha256": digest.hexdigest()},
        }

    def reap_idle(self) -> None:
        now = time.monotonic()
        with self._locks_guard:
            entries = list(self._channels.items())
        for resource_id, channel in entries:
            if channel.last_used + self.idle_timeout > now:
                continue
            with self._lock(resource_id):
                if self._channels.get(resource_id) is channel:
                    self._channels.pop(resource_id)
                    channel.close()

    def close_all(self) -> None:
        channels = list(self._channels.values())
        self._channels.clear()
        for channel in channels:
            channel.close()


class _PinnedHostKeyPolicy(_paramiko.MissingHostKeyPolicy if _paramiko else object):
    def __init__(self, fingerprint: str) -> None:
        self.fingerprint = fingerprint

    def missing_host_key(self, client, hostname, key) -> None:
        actual = "SHA256:" + base64.urlsafe_b64encode(
            hashlib.sha256(key.asbytes()).digest()
        ).rstrip(b"=").decode()
        if not hmac.compare_digest(actual, self.fingerprint):
            raise RuntimeError("SFTP host key does not match the pinned fingerprint")


class _SftpChannel:
    def __init__(self, session_id: str, client, sftp, root: str) -> None:
        self.session_id = session_id
        self.client = client
        self.sftp = sftp
        self.root = root
        self.last_used = time.monotonic()

    def close(self) -> None:
        for item in (self.sftp, self.client):
            try:
                item.close()
            except Exception:  # noqa: BLE001 - idempotent cleanup
                pass


class SftpRuntime:
    """Root- and symlink-confined Paramiko SFTP runtime."""

    def __init__(self, idle_timeout: float = FILE_TRANSFER_IDLE_TIMEOUT) -> None:
        if _paramiko is None:
            self.available = False
        else:
            self.available = True
        self.idle_timeout = idle_timeout
        self._channels: dict[str, _SftpChannel] = {}
        self._locks_guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def _lock(self, resource_id: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks.setdefault(resource_id, threading.Lock())

    @staticmethod
    def _destination(metadata: dict) -> tuple[str, int, str, str]:
        try:
            _validate_transfer_destination(metadata, "sftp")
            fingerprint = _normalize_host_key(metadata["host_key_sha256"])
            return (
                metadata["host"],
                int(metadata["port"]),
                str(metadata["root"]),
                fingerprint,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("SFTP resource metadata is invalid") from exc

    @staticmethod
    def _private_key(value: str, passphrase: str):
        stream = io.StringIO(value)
        try:
            for name in ("RSAKey", "ECDSAKey", "Ed25519Key", "DSSKey"):
                key_type = getattr(_paramiko, name, None)
                if key_type is None:
                    continue
                stream.seek(0)
                try:
                    return key_type.from_private_key(stream, password=passphrase or None)
                except Exception:  # noqa: BLE001 - try the next supported key type
                    continue
        finally:
            stream.close()
        raise ValueError("SFTP private key is not supported")

    def _open(self, config: dict, payload: dict, metadata: dict) -> dict:
        if not self.available:
            return {"success": False, "message": "Paramiko is required for SFTP"}
        session_id = str(payload.get("session_id", ""))
        resource_id = str(payload.get("resource_id", ""))
        existing = self._channels.get(resource_id)
        if existing is not None and existing.session_id == session_id:
            existing.last_used = time.monotonic()
            return {"success": True, "message": "SFTP connection already open", "data": {"root": "/"}}
        if existing is not None:
            self._channels.pop(resource_id)
            existing.close()
        host, port, root, fingerprint = self._destination(metadata)
        auth = _file_auth_body(config, payload)
        (payload.get("params") or {}).pop("auth", None)
        client = _paramiko.SSHClient()
        client.set_missing_host_key_policy(_PinnedHostKeyPolicy(fingerprint))
        key = None
        password = None
        private_key = None
        passphrase = ""
        try:
            kwargs = {
                "hostname": host,
                "port": port,
                "username": auth["username"],
                "timeout": 10,
                "banner_timeout": 10,
                "auth_timeout": 10,
                "look_for_keys": False,
                "allow_agent": False,
            }
            password = auth.pop("password", None)
            private_key = auth.pop("private_key", None)
            passphrase = auth.pop("passphrase", "")
            auth.clear()
            if password is not None:
                kwargs["password"] = password
            elif private_key is not None:
                key = self._private_key(private_key, passphrase)
                kwargs["pkey"] = key
            client.connect(**kwargs)
            sftp = client.open_sftp()
            resolved_root = self._resolve_sftp_path(sftp, root, root, directory=True)
            self._channels[resource_id] = _SftpChannel(
                session_id, client, sftp, resolved_root
            )
            return {"success": True, "message": "SFTP connection opened", "data": {"root": "/"}}
        except Exception:
            client.close()
            raise
        finally:
            auth.clear()
            key = None
            password = None
            private_key = None
            passphrase = ""

    @staticmethod
    def _assert_sftp_path(sftp, remote: str, *, directory: bool, allow_missing_leaf=False) -> None:
        parts = [part for part in remote.split("/") if part]
        current = "/"
        for index, part in enumerate(parts):
            current = posixpath.join(current, part)
            leaf = index == len(parts) - 1
            try:
                attributes = sftp.lstat(current)
            except FileNotFoundError:
                if allow_missing_leaf and leaf:
                    return
                raise ValueError("SFTP path does not exist")
            if stat.S_ISLNK(attributes.st_mode):
                raise ValueError("SFTP symlinks are not allowed")
            if not leaf and not stat.S_ISDIR(attributes.st_mode):
                raise ValueError("SFTP path component is not a directory")
            if leaf and directory and not stat.S_ISDIR(attributes.st_mode):
                raise ValueError("SFTP path is not a directory")
            if leaf and not directory and stat.S_ISDIR(attributes.st_mode):
                raise ValueError("SFTP path is not a file")

    @classmethod
    def _resolve_sftp_path(
        cls,
        sftp,
        root: str,
        remote: str,
        *,
        directory: bool,
        allow_missing_leaf: bool = False,
    ) -> str:
        canonical_root = str(sftp.normalize(root))
        if canonical_root != root:
            cls._assert_sftp_path(sftp, canonical_root, directory=True)
        cls._assert_sftp_path(
            sftp,
            remote,
            directory=directory,
            allow_missing_leaf=allow_missing_leaf,
        )
        try:
            resolved = str(sftp.normalize(remote))
        except OSError:
            if not allow_missing_leaf:
                raise
            resolved = posixpath.normpath(remote)
        if resolved != posixpath.normpath(remote):
            raise ValueError("SFTP symlink resolution is not allowed")
        if resolved != canonical_root and not resolved.startswith(canonical_root + "/"):
            raise ValueError("SFTP path escapes the configured root")
        return resolved

    @staticmethod
    def _sftp_file_identity(attributes) -> tuple[str, tuple[int, ...]] | None:
        mode = getattr(attributes, "st_mode", None)
        if not isinstance(mode, int) or not stat.S_ISREG(mode):
            return None
        inode = getattr(attributes, "st_ino", None)
        device = getattr(attributes, "st_dev", None)
        if isinstance(inode, int) and inode > 0 and isinstance(device, int) and device >= 0:
            return ("strong", (device, inode, stat.S_IFMT(mode)))
        size = getattr(attributes, "st_size", None)
        modified = getattr(attributes, "st_mtime", None)
        uid = getattr(attributes, "st_uid", None)
        gid = getattr(attributes, "st_gid", None)
        if (
            not isinstance(size, int)
            or size < 0
            or not isinstance(modified, int)
            or modified < 0
        ):
            return None
        return (
            "weak",
            (
                stat.S_IFMT(mode),
                size,
                modified,
                uid if isinstance(uid, int) and uid >= 0 else -1,
                gid if isinstance(gid, int) and gid >= 0 else -1,
            ),
        )

    @classmethod
    def _assert_handle_identity(
        cls,
        *,
        expected,
        path_attrs,
        handle_attrs,
    ) -> None:
        expected_identity = cls._sftp_file_identity(expected)
        path_identity = cls._sftp_file_identity(path_attrs)
        handle_identity = cls._sftp_file_identity(handle_attrs)
        if expected_identity is None or path_identity is None or handle_identity is None:
            raise ValueError("SFTP server did not provide a stable file identity")
        if expected_identity[0] != path_identity[0] or expected_identity[0] != handle_identity[0]:
            raise ValueError("SFTP server did not provide a stable file identity")
        if not (expected_identity[1] == path_identity[1] and expected_identity[1] == handle_identity[1]):
            raise ValueError("SFTP path changed during open")

    @classmethod
    def _open_sftp_file(cls, sftp, remote: str, mode: str, attributes=None):
        handle = sftp.open(remote, mode)
        try:
            current = sftp.lstat(remote)
            if stat.S_ISLNK(current.st_mode):
                raise ValueError("SFTP symlink escape detected during open")
            baseline = attributes if attributes is not None else current
            cls._assert_handle_identity(
                expected=baseline,
                path_attrs=current,
                handle_attrs=handle.stat(),
            )
            if str(sftp.normalize(remote)) != posixpath.normpath(remote):
                raise ValueError("SFTP symlink escape detected during open")
            return handle
        except Exception:
            handle.close()
            raise

    def execute(self, config: dict, payload: dict, metadata: dict) -> dict:
        operation = str(payload.get("operation", "")).strip().lower()
        resource_id = str(payload.get("resource_id", ""))
        session_id = str(payload.get("session_id", ""))
        with self._lock(resource_id):
            if operation == "open":
                return self._open(config, payload, metadata)
            if operation == "close":
                channel = self._channels.get(resource_id)
                if channel is not None and channel.session_id == session_id:
                    self._channels.pop(resource_id)
                    channel.close()
                return {"success": True, "message": "SFTP connection closed"}
            channel = self._channels.get(resource_id)
            if channel is None or channel.session_id != session_id:
                return {"success": False, "message": "SFTP connection is not open"}
            channel.last_used = time.monotonic()
            params = payload.get("params") or {}
            try:
                if operation == "list":
                    return self._list(channel, str(params.get("path", "/")))
                if operation == "upload":
                    return self._upload(config, channel, params)
                if operation == "download":
                    return self._download(config, channel, params)
            except (OSError, RuntimeError, ValueError) as exc:
                self._channels.pop(resource_id, None)
                channel.close()
                return {"success": False, "message": f"SFTP operation failed: {exc.__class__.__name__}"}
        return {"success": False, "message": f"Unsupported SFTP operation '{operation}'"}

    def _list(self, channel: _SftpChannel, requested: str) -> dict:
        remote = _remote_file_path(channel.root, requested)
        remote = self._resolve_sftp_path(
            channel.sftp, channel.root, remote, directory=True
        )
        attributes = channel.sftp.listdir_attr(remote)
        entries = []
        for item in attributes[:1000]:
            if item.filename in {"", ".", ".."} or "/" in item.filename or "\\" in item.filename:
                continue
            mode = item.st_mode
            if stat.S_ISLNK(mode):
                continue
            entries.append(
                {
                    "name": item.filename,
                    "path": posixpath.join(requested, item.filename).replace("//", "/"),
                    "kind": "directory" if stat.S_ISDIR(mode) else "file",
                    "size_bytes": int(item.st_size) if stat.S_ISREG(mode) else None,
                    "modified_at": datetime.fromtimestamp(int(item.st_mtime), UTC).isoformat()
                    if item.st_mtime is not None
                    else None,
                }
            )
        return {"success": True, "message": "SFTP directory listed", "data": {"entries": entries, "truncated": len(attributes) > 1000}}

    def _upload(self, config: dict, channel: _SftpChannel, params: dict) -> dict:
        remote = _remote_file_path(channel.root, params.get("path"))
        parent = posixpath.dirname(remote)
        parent = self._resolve_sftp_path(
            channel.sftp, channel.root, parent, directory=True
        )
        remote = posixpath.join(parent, posixpath.basename(remote))
        temporary = f".targethub-{uuid.uuid4().hex}.part"
        temporary = posixpath.join(parent, temporary)
        self._assert_sftp_path(
            channel.sftp, remote, directory=False, allow_missing_leaf=True
        )
        expected = int(params.get("size_bytes"))
        checksum = str(params.get("sha256", "")).lower()
        try:
            with _transfer_request(
                config, str(params.get("source_url")), method="GET"
            ) as response:
                reader = _HashingReader(response)
                with self._open_sftp_file(channel.sftp, temporary, "xb") as destination:
                    self._assert_sftp_path(
                        channel.sftp, parent, directory=True
                    )
                    while chunk := reader.read(FILE_TRANSFER_CHUNK_BYTES):
                        destination.write(chunk)
            if reader.size != expected or reader.hexdigest() != checksum:
                raise ValueError("SFTP upload checksum or length mismatch")
            current_parent = self._resolve_sftp_path(
                channel.sftp, channel.root, parent, directory=True
            )
            if current_parent != parent:
                raise ValueError("SFTP path changed during upload")
            channel.sftp.posix_rename(temporary, remote)
        except Exception:
            try:
                channel.sftp.remove(temporary)
            except OSError:
                pass
            raise
        return {
            "success": True,
            "message": "SFTP upload completed",
            "data": {"path": str(params.get("path")), "bytes": reader.size, "sha256": reader.hexdigest()},
        }

    def _download(self, config: dict, channel: _SftpChannel, params: dict) -> dict:
        remote = _remote_file_path(channel.root, params.get("path"))
        remote = self._resolve_sftp_path(
            channel.sftp, channel.root, remote, directory=False
        )
        attributes = channel.sftp.lstat(remote)
        size = int(attributes.st_size)
        if not stat.S_ISREG(attributes.st_mode):
            raise ValueError("SFTP download is not a regular file")
        _reserve_download_sink(config, str(params.get("sink_url")), size)
        digest = hashlib.sha256()
        actual = 0
        with self._open_sftp_file(channel.sftp, remote, "rb", attributes) as source, _StreamingSink(
            config, str(params.get("sink_url")), size
        ) as sink:
            while chunk := source.read(FILE_TRANSFER_CHUNK_BYTES):
                actual += len(chunk)
                if actual > MAX_FILE_TRANSFER_BYTES:
                    raise ValueError("SFTP download exceeds the Agent limit")
                digest.update(chunk)
                sink.write(chunk)
            if actual != size:
                raise ValueError("SFTP download length changed")
            sink_result = sink.finish()
        if sink_result.get("sha256") != digest.hexdigest():
            raise ValueError("SFTP download sink checksum mismatch")
        return {
            "success": True,
            "message": "SFTP download completed",
            "data": {"path": str(params.get("path")), "bytes": size, "sha256": digest.hexdigest()},
        }

    def reap_idle(self) -> None:
        now = time.monotonic()
        for resource_id, channel in list(self._channels.items()):
            if channel.last_used + self.idle_timeout > now:
                continue
            with self._lock(resource_id):
                if self._channels.get(resource_id) is channel:
                    self._channels.pop(resource_id)
                    channel.close()

    def close_all(self) -> None:
        channels = list(self._channels.values())
        self._channels.clear()
        for channel in channels:
            channel.close()


class OperationRouter:
    """Dispatch hub operations to the runtime for their resource type."""

    def __init__(self, config: dict, managed_ready: bool = True) -> None:
        self.config = config
        self._config_guard = threading.Lock()
        self._managed_ready = managed_ready
        self._known_serial_paths: set[str] = set()
        self.serial = SerialRuntime(
            allowed_paths=self.allowed_serial_paths,
            idle_timeout=float(config.get("serial_idle_timeout", DEFAULT_SERIAL_IDLE_TIMEOUT)),
        )
        self.tunnel = TcpRuntime(
            idle_timeout=float(config.get("serial_idle_timeout", DEFAULT_SERIAL_IDLE_TIMEOUT))
        )
        self.terminal = TerminalRuntime(
            idle_timeout=float(config.get("terminal_idle_timeout", DEFAULT_TERMINAL_IDLE_TIMEOUT))
        )
        self.ftp = FtpRuntime(
            idle_timeout=float(config.get("file_transfer_idle_timeout", FILE_TRANSFER_IDLE_TIMEOUT))
        )
        self.sftp = SftpRuntime(
            idle_timeout=float(config.get("file_transfer_idle_timeout", FILE_TRANSFER_IDLE_TIMEOUT))
        )
        self.deploy = DeployRuntime()
        self._resource_locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def remember_resources(self, resources: list[dict]) -> None:
        """Record serial devices from the latest discovery; only these may be opened."""
        self._known_serial_paths = {
            str((item.get("metadata") or {}).get("path") or item["resource_key"])
            for item in resources
            if item.get("resource_type") == "serial"
        }

    def allowed_serial_paths(self) -> set[str]:
        configured = {
            str((item.get("metadata") or {}).get("path") or item.get("resource_key"))
            for item in self.config.get("resources", [])
            if item.get("resource_type") == "serial"
        }
        return self._known_serial_paths | configured

    def _local_metadata(self, resource_key: str) -> dict | None:
        with self._config_guard:
            config = copy.deepcopy(self.config)
            managed_ready = self._managed_ready
        for item in config.get("resources", []):
            if item.get("resource_key") == resource_key:
                return item.get("metadata") or {}
        if managed_ready:
            try:
                for item in resolve_managed_resources(config):
                    if item.get("resource_key") == resource_key:
                        return item.get("metadata") or {}
            except ManagedConfigValidationError:
                return None
        return None

    def set_config(self, config: dict) -> None:
        with self._config_guard:
            self.config = copy.deepcopy(config)

    def set_managed_ready(self, ready: bool) -> None:
        with self._config_guard:
            self._managed_ready = ready

    def _lock_for(self, resource_key: str) -> threading.Lock:
        with self._locks_guard:
            return self._resource_locks.setdefault(resource_key, threading.Lock())

    def execute(self, payload: dict) -> dict:
        resource_type = str(payload.get("resource_type", ""))
        operation = str(payload.get("operation", "")).strip().lower()
        params = payload.get("params") or {}
        if resource_type == "serial":
            return self.serial.execute(payload)
        if resource_type in {"ftp", "sftp"}:
            metadata = self._local_metadata(str(payload.get("resource_key", "")))
            if metadata is None:
                return {"success": False, "message": "Resource is not configured on this Agent"}
            with self._lock_for(f"{resource_type}:{payload.get('resource_key', '')}"):
                return getattr(self, resource_type).execute(self.config, payload, metadata)
        if resource_type == "tunnel":
            metadata = self._local_metadata(str(payload.get("resource_key", "")))
            if metadata is None:
                return {"success": False, "message": "Resource is not configured on this Agent"}
            transport = params.get("transport")
            if transport == "terminal":
                return self.terminal.execute(self.config, payload, metadata)
            if transport == "raw" or ("transport" not in params):
                return self.tunnel.execute(payload, metadata)
            if transport in {None, ""}:
                return {
                    "success": False,
                    "message": "Tunnel transport marker is invalid",
                }
            if transport != "raw":
                return {"success": False, "message": f"Unsupported tunnel transport '{transport}'"}
            return self.tunnel.execute(payload, metadata)
        if resource_type == "deploy":
            resource_key = str(payload.get("resource_key", ""))
            metadata = self._local_metadata(resource_key)
            if metadata is None:
                return {"success": False, "message": "Resource is not configured on this Agent"}
            with self._lock_for(resource_key):
                return self.deploy.execute(operation, params, metadata)
        return {"success": False, "message": f"Unsupported resource type '{resource_type}'"}


def run_operation(config: dict, router: OperationRouter, operation: dict, request_timeout: int) -> None:
    try:
        try:
            execution = router.execute(operation)
        except Exception as exc:  # noqa: BLE001 - report instead of letting the hub time out
            if operation.get("resource_type") in {"ftp", "sftp"}:
                execution = {
                    "success": False,
                    "message": f"Agent file operation failed: {exc.__class__.__name__}",
                }
            else:
                execution = {
                    "success": False,
                    "message": f"Agent error: {exc.__class__.__name__}: {exc}",
                }
        complete_operation(
            config,
            operation_id=str(operation["id"]),
            success=bool(execution.get("success")),
            message=str(execution.get("message", "")),
            data=execution.get("data") if isinstance(execution.get("data"), dict) else {},
            request_timeout=request_timeout,
        )
    except Exception as exc:  # the hub times the operation out if completion is never reported
        log.warning(
            _redact(
                f"operation {operation.get('id')} failed: {exc}",
                [
                    str(config.get("credential", "")),
                    str(config.get("config_signing_key", "")),
                ],
            )
        )


def _jittered(delay: int) -> float:
    return delay * random.uniform(0.5, 1.0)


def _handle_stop(_signum: int, _frame: object) -> None:
    _stop.set()


class AgentLoop:
    """Heartbeat thread + operation poller feeding a bounded worker pool."""

    def __init__(
        self,
        config: dict,
        router: OperationRouter,
        config_path: Path | None = None,
    ) -> None:
        self.config = config
        self.router = router
        self.config_path = config_path or Path(DEFAULT_CONFIG_PATH)
        self.interval = max(5, int(config.get("heartbeat_interval", DEFAULT_INTERVAL)))
        self.request_timeout = max(5, int(config.get("request_timeout", DEFAULT_REQUEST_TIMEOUT)))
        self.poll_wait = max(1, min(int(config.get("operation_poll_wait_seconds", DEFAULT_OPERATION_POLL_WAIT_SECONDS)), 25))
        self.max_workers = max(1, min(int(config.get("max_concurrent_operations", DEFAULT_MAX_CONCURRENT_OPERATIONS)), 32))
        self._inflight = threading.Semaphore(self.max_workers)
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="op")
        self._secrets = [
            str(config.get("credential", "")),
            str(config.get("config_signing_key", "")),
        ]

    def _warn(self, message: str) -> None:
        log.warning(_redact(message, self._secrets))

    def heartbeat_loop(self) -> None:
        delay = 0
        while not _stop.is_set():
            try:
                resources = discover_resources(self.config)
                self.router.remember_resources(resources)
                heartbeat(self.config, request_timeout=self.request_timeout, resources=resources)
                delay = 0
                sd_notify("WATCHDOG=1")
                _stop.wait(self.interval)
            except Exception as exc:  # keep the service alive through transient failures
                delay = _next_retry_delay(delay)
                self._warn(f"heartbeat error: {exc}; retrying in {delay}s")
                _stop.wait(_jittered(delay))

    def maintenance_loop(self) -> None:
        while not _stop.is_set():
            for name in ("serial", "tunnel", "terminal", "ftp", "sftp"):
                try:
                    getattr(self.router, name).reap_idle()
                except Exception as exc:  # noqa: BLE001 - keep the remaining runtimes safe
                    self._warn(f"{name} idle cleanup error: {exc}")
            _stop.wait(1)

    def _run(self, operation: dict) -> None:
        try:
            run_operation(self.config, self.router, operation, self.request_timeout)
        finally:
            self._inflight.release()

    def poll_loop(self) -> None:
        delay = 0
        while not _stop.is_set():
            if not self._inflight.acquire(timeout=1):
                continue
            try:
                result = poll_operation(
                    self.config,
                    wait_seconds=self.poll_wait,
                    request_timeout=max(self.request_timeout, self.poll_wait + 10),
                )
                delay = 0
            except Exception as exc:
                self._inflight.release()
                delay = _next_retry_delay(delay)
                self._warn(f"operation poll error: {exc}; retrying in {delay}s")
                _stop.wait(_jittered(delay))
                continue
            operation = result.get("operation")
            if not operation:
                self._inflight.release()
                continue
            self._pool.submit(self._run, operation)

    def sync_config_once(self) -> None:
        sync_managed_config(
            self.config,
            self.config_path,
            self.router,
            request_timeout=self.request_timeout,
        )
        self._secrets = [
            str(self.config.get("credential", "")),
            str(self.config.get("config_signing_key", "")),
        ]

    def config_sync_loop(self) -> None:
        delay = 0
        while not _stop.is_set():
            try:
                self.sync_config_once()
                delay = 0
                _stop.wait(self.interval)
            except Exception as exc:
                delay = _next_retry_delay(delay)
                self._warn(f"config sync error: {exc}; retrying in {delay}s")
                _stop.wait(_jittered(delay))

    def run(self) -> None:
        try:
            self.sync_config_once()
        except Exception as exc:
            self._warn(f"initial config sync error: {exc}")
        threads = [
            threading.Thread(target=self.heartbeat_loop, name="heartbeat", daemon=True),
            threading.Thread(target=self.poll_loop, name="poller", daemon=True),
            threading.Thread(target=self.config_sync_loop, name="config-sync", daemon=True),
            threading.Thread(
                target=self.maintenance_loop,
                name="terminal-maintenance",
                daemon=True,
            ),
        ]
        for thread in threads:
            thread.start()
        sd_notify("READY=1")
        while not _stop.wait(1):
            pass
        for thread in threads:
            thread.join(timeout=self.poll_wait + 15)
        self._pool.shutdown(wait=True, cancel_futures=True)


def main() -> int:
    ensure_supported_platform()
    parser = argparse.ArgumentParser(description="TargetHub Agent")
    parser.add_argument("--config", default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--insecure", action="store_true", help="allow a plain http:// TargetHub URL")
    parser.add_argument(
        "--enroll-only",
        action="store_true",
        help="exchange the enrollment token for a credential, save it, and exit",
    )
    parser.add_argument("--version", action="version", version=f"targethub-agent {AGENT_VERSION_LABEL}")
    args = parser.parse_args()
    # journald / the Windows task log capture stderr and add timestamps.
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)
    if hasattr(signal, "SIGBREAK"):  # pragma: no cover - Windows console close
        signal.signal(signal.SIGBREAK, _handle_stop)

    config_path = Path(args.config)
    config = load_config(config_path)
    validate_hub_url(config, args.insecure)
    configure_tls(config)
    request_timeout = max(5, int(config.get("request_timeout", DEFAULT_REQUEST_TIMEOUT)))

    enrollment_delay = 0
    while config.get("enrollment_token") and not _stop.is_set():
        try:
            enroll(config, config_path, request_timeout=request_timeout)
        except Exception as exc:
            if _is_fatal_enrollment_error(exc):
                log.error("enrollment failed permanently; create a new enrollment token")
                return 1
            enrollment_delay = _next_retry_delay(enrollment_delay)
            log.warning(
                _redact(
                    f"enrollment error: {exc}; retrying in {enrollment_delay}s",
                    [str(config.get("enrollment_token", ""))],
                )
            )
            _stop.wait(_jittered(enrollment_delay))

    if _stop.is_set():
        return 0
    if not config.get("agent_id") or not config.get("credential"):
        raise RuntimeError("Agent is not enrolled. Provide an enrollment token in the configuration.")
    if args.enroll_only:
        log.info("Agent enrollment verified and saved to %s", config_path)
        return 0

    log.info(
        "TargetHub Agent %s running as %s on %s (serial backend: %s)",
        AGENT_VERSION_LABEL,
        config["agent_id"],
        sys.platform,
        "pyserial" if _pyserial is not None else "termios",
    )
    try:
        managed_ready = reconcile_managed_config(config, config_path, request_timeout)
    except Exception as exc:
        log.warning(
            _redact(
                f"managed config recovery error: {exc}; managed routes disabled",
                [
                    str(config.get("credential", "")),
                    str(config.get("config_signing_key", "")),
                ],
            )
        )
        managed_ready = False
    config["_managed_routes_ready"] = managed_ready
    router = OperationRouter(config, managed_ready=managed_ready)
    try:
        AgentLoop(config, router, config_path).run()
    finally:
        sd_notify("STOPPING=1")
        router.serial.close_all()
        router.tunnel.close_all()
        router.terminal.close_all()
        router.ftp.close_all()
        router.sftp.close_all()
    log.info("TargetHub Agent stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
