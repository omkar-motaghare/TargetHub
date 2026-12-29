"""Synchronous client for the TargetHub REST API (/api/v1).

Authenticate with a personal API token (``thp_...``, recommended for scripts
and CI) or with :meth:`TargetHubClient.login` for interactive use.
"""

from __future__ import annotations

import os
import ssl
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Self

import httpx

TERMINAL_OPERATION_STATES = {"completed", "failed", "cancelled", "timed_out"}


class TargetHubError(Exception):
    def __init__(self, status_code: int, detail: str):
        super().__init__(f"{status_code}: {detail}")
        self.status_code = status_code
        self.detail = detail


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text or response.reason_phrase
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):
        return "; ".join(str(item.get("msg", item)) if isinstance(item, dict) else str(item) for item in detail)
    return str(detail if detail is not None else body)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class TargetHubClient:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        *,
        timeout: float = 60.0,
        verify: bool | str = True,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.refresh_token: str | None = None
        self._username: str | None = None
        self.verify = verify
        self._http = httpx.Client(
            base_url=f"{self.base_url}/api/v1",
            timeout=timeout,
            verify=verify,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, path: str, *, raw: bool = False, **kwargs: Any) -> Any:
        for attempt in (1, 2):
            request_kwargs = dict(kwargs)
            headers = dict(request_kwargs.pop("headers", {}) or {})
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                response = self._http.request(method, path, headers=headers, **request_kwargs)
            except httpx.HTTPError as error:
                raise TargetHubError(0, f"cannot reach TargetHub: {error}") from error
            if response.status_code == 401 and attempt == 1 and self.refresh_token and not path.startswith("/auth/"):
                self._refresh()
                continue
            if response.status_code >= 400:
                raise TargetHubError(response.status_code, _detail(response))
            if raw:
                return response.text
            return response.json() if response.content else None
        raise AssertionError("unreachable")  # pragma: no cover

    def _request_bytes(self, method: str, path: str, **kwargs: Any) -> bytes:
        for attempt in (1, 2):
            request_kwargs = dict(kwargs)
            headers = dict(request_kwargs.pop("headers", {}) or {})
            if self.token:
                headers["Authorization"] = f"Bearer {self.token}"
            try:
                response = self._http.request(method, path, headers=headers, **request_kwargs)
            except httpx.HTTPError as error:
                raise TargetHubError(0, f"cannot reach TargetHub: {error}") from error
            if response.status_code == 401 and attempt == 1 and self.refresh_token and not path.startswith("/auth/"):
                self._refresh()
                continue
            if response.status_code >= 400:
                raise TargetHubError(response.status_code, _detail(response))
            return response.content
        raise AssertionError("unreachable")  # pragma: no cover

    def _refresh(self) -> None:
        body = self._request("POST", "/auth/refresh", json={"refresh_token": self.refresh_token})
        self.token = body["access_token"]
        self.refresh_token = body.get("refresh_token")

    # ------------------------------------------------------------------ auth

    def login(self, username: str, password: str) -> str:
        body = self._request(
            "POST", "/auth/token", data={"username": username, "password": password, "grant_type": ""}
        )
        self.token = body["access_token"]
        self.refresh_token = body.get("refresh_token")
        self._username = username
        return self.token

    def me(self) -> dict[str, Any]:
        return self._request("GET", "/auth/me")

    def username(self) -> str:
        if self._username is None:
            self._username = self.me()["username"]
        return self._username

    def create_api_token(self, name: str, expires_days: int | None = None) -> dict[str, Any]:
        return self._request("POST", "/auth/api-tokens", json={"name": name, "expires_days": expires_days})

    def list_api_tokens(self) -> list[dict[str, Any]]:
        return self._request("GET", "/auth/api-tokens")

    def revoke_api_token(self, token_id: str) -> None:
        self._request("DELETE", f"/auth/api-tokens/{token_id}")

    # ------------------------------------------------------------------ targets

    def list_targets(self) -> list[dict[str, Any]]:
        return self._request("GET", "/targets")

    def get_target(self, target_id: str) -> dict[str, Any]:
        return self._request("GET", f"/targets/{target_id}")

    def find_target(self, name_or_id: str) -> dict[str, Any]:
        """Look a target up by exact id or (case-insensitive) name."""
        for target in self.list_targets():
            if target["id"] == name_or_id or target["name"].lower() == name_or_id.lower():
                return target
        raise TargetHubError(404, f"Target '{name_or_id}' not found")

    def policy(self) -> dict[str, Any]:
        return self._request("GET", "/settings/policy")

    # ------------------------------------------------------------------ reservations

    def list_reservations(self, target_id: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        params = {key: value for key, value in {"target_id": target_id, "status": status}.items() if value}
        return self._request("GET", "/reservations", params=params or None)

    def calendar(self, start: datetime | None = None, end: datetime | None = None) -> list[dict[str, Any]]:
        params = {}
        if start:
            params["from"] = _iso(start)
        if end:
            params["to"] = _iso(end)
        return self._request("GET", "/reservations/calendar", params=params or None)

    def create_reservation(
        self, target_id: str, starts_at: str, ends_at: str, note: str | None = None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"target_id": target_id, "starts_at": starts_at, "ends_at": ends_at}
        if note:
            body["note"] = note
        return self._request("POST", "/reservations", json=body)

    def reserve(self, target: str, minutes: int = 60, note: str | None = None) -> dict[str, Any]:
        """Reserve a target (name or id) starting now."""
        now = datetime.now(UTC)
        return self.create_reservation(
            self.find_target(target)["id"], _iso(now), _iso(now + timedelta(minutes=minutes)), note
        )

    def extend_reservation(self, reservation_id: str, minutes: int) -> dict[str, Any]:
        return self._request("POST", f"/reservations/{reservation_id}/extend", json={"extend_minutes": minutes})

    def release_reservation(self, reservation_id: str) -> dict[str, Any]:
        return self._request("POST", f"/reservations/{reservation_id}/release")

    # ------------------------------------------------------------------ waitlist

    def join_waitlist(
        self, *, target_id: str, minutes: int = 60, note: str | None = None
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/waitlist",
            json={"target_id": target_id, "duration_minutes": minutes, "note": note},
        )

    def list_waitlist(self) -> list[dict[str, Any]]:
        return self._request("GET", "/waitlist")

    def get_waitlist_entry(self, entry_id: str) -> dict[str, Any]:
        return self._request("GET", f"/waitlist/{entry_id}")

    def leave_waitlist(self, entry_id: str) -> dict[str, Any]:
        return self._request("DELETE", f"/waitlist/{entry_id}")

    def wait_for_reservation(
        self,
        *,
        target_id: str,
        minutes: int = 60,
        timeout: float = 3600,
        poll: float = 5,
        note: str | None = None,
    ) -> dict[str, Any]:
        """Join the waitlist and block until a reservation is granted (or raise on timeout).

        Handy in CI: ``wait_for_reservation(target_id="...", minutes=30)``.
        """
        entry = self.join_waitlist(target_id=target_id, minutes=minutes, note=note)
        deadline = time.monotonic() + timeout
        try:
            while True:
                if entry.get("reservation_id"):
                    reservation_id = entry["reservation_id"]
                    return next(
                        item for item in self.list_reservations(status="active") if item["id"] == reservation_id
                    )
                if entry["status"] not in {"waiting", "processing"}:
                    raise TargetHubError(409, f"Waitlist entry {entry['status']}")
                if time.monotonic() >= deadline:
                    raise TargetHubError(408, "Timed out waiting for a target")
                time.sleep(poll)
                entry = self.get_waitlist_entry(entry["id"])
        except BaseException:
            if entry.get("status") == "waiting":
                try:
                    self.leave_waitlist(entry["id"])
                except TargetHubError:
                    pass
            raise

    # ------------------------------------------------------------------ sessions

    def list_sessions(self) -> list[dict[str, Any]]:
        return self._request("GET", "/sessions")

    def open_session(
        self, reservation_id: str, capability_type: str, capability_id: str | None = None
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            "/sessions",
            json={"reservation_id": reservation_id, "capability_type": capability_type, "capability_id": capability_id},
        )

    def close_session(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", f"/sessions/{session_id}/close")

    def operations(self, session_id: str) -> list[str]:
        return self._request("GET", f"/sessions/{session_id}/operations")["operations"]

    def execute(self, session_id: str, operation: str, **params: Any) -> dict[str, Any]:
        return self._request(
            "POST", f"/sessions/{session_id}/execute", json={"operation": operation, "params": params}
        )

    def submit(self, session_id: str, operation: str, **params: Any) -> dict[str, Any]:
        """Queue an Agent operation without waiting (returns ``operation_id``)."""
        return self._request(
            "POST",
            f"/sessions/{session_id}/execute",
            params={"wait": "false"},
            json={"operation": operation, "params": params},
        )

    def operation_status(self, session_id: str, operation_id: str) -> dict[str, Any]:
        return self._request("GET", f"/sessions/{session_id}/operations/{operation_id}")

    def wait_operation(
        self, session_id: str, operation_id: str, timeout: float = 900, poll: float = 1.5
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            status = self.operation_status(session_id, operation_id)
            if status["status"] in TERMINAL_OPERATION_STATES:
                if status["status"] != "completed":
                    raise TargetHubError(409, status.get("message") or f"operation {status['status']}")
                return status
            if time.monotonic() >= deadline:
                raise TargetHubError(408, "Timed out waiting for the operation")
            time.sleep(poll)

    # ------------------------------------------------------------------ capability helpers

    def serial_open(self, session_id: str) -> dict[str, Any]:
        return self.execute(session_id, "open")

    def serial_write(self, session_id: str, text: str) -> dict[str, Any]:
        return self._request("POST", f"/sessions/{session_id}/serial/write", json={"text": text})

    def serial_read(self, session_id: str, size: int = 4096, wait_ms: int = 0) -> str:
        params: dict[str, Any] = {"size": size}
        if wait_ms:
            params["wait_ms"] = wait_ms
        body = self._request("GET", f"/sessions/{session_id}/serial/read", params=params)
        return (body.get("data") or {}).get("data_text", "")

    def serial_expect(self, session_id: str, pattern: str, timeout: float = 30) -> str:
        """Read until ``pattern`` appears (plain substring); returns everything read."""
        deadline = time.monotonic() + timeout
        received = ""
        while pattern not in received:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TargetHubError(408, f"'{pattern}' not seen within {timeout}s")
            received += self.serial_read(session_id, size=65536, wait_ms=int(min(remaining, 2) * 1000))
        return received

    def serial_log(self, session_id: str, include_input: bool = False) -> str:
        params = {"include_input": "true"} if include_input else None
        return self._request("GET", f"/sessions/{session_id}/serial/log", params=params, raw=True)

    def serial_ws_url(self, session_id: str) -> str:
        return self.base_url.replace("http", "ws", 1) + f"/api/v1/sessions/{session_id}/serial/ws"

    def tunnel_ws_url(self, session_id: str) -> str:
        return self.base_url.replace("http", "ws", 1) + f"/api/v1/sessions/{session_id}/tunnel/ws"

    def websocket_connect_kwargs(self) -> dict[str, Any]:
        """TLS options for ``websockets.connect`` matching the REST client's verification."""
        if not self.serial_ws_url("").startswith("wss:") or self.verify is True:
            return {}
        if self.verify is False:
            return {"ssl": ssl._create_unverified_context()}
        return {"ssl": ssl.create_default_context(cafile=str(self.verify))}

    def power(self, session_id: str, operation: str) -> dict[str, Any]:
        return self.execute(session_id, operation)

    def deploy(
        self,
        session_id: str,
        url: str | None = None,
        sha256: str | None = None,
        wait: bool = True,
        timeout: float = 900,
        *,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        """Deploy by ``url`` + ``sha256``, or by the id of an artifact uploaded with ``upload_artifact``."""
        if artifact_id:
            queued = self.submit(session_id, "deploy", artifact_id=artifact_id)
        elif url and sha256:
            queued = self.submit(session_id, "deploy", url=url, sha256=sha256)
        else:
            raise ValueError("deploy needs either artifact_id or both url and sha256")
        if not wait or not queued.get("operation_id"):
            return queued
        return self.wait_operation(session_id, queued["operation_id"], timeout=timeout)

    # ------------------------------------------------------------------ file transfer

    def open_file_session(
        self,
        session_id: str,
        *,
        username: str,
        password: str | None = None,
        private_key: str | None = None,
        passphrase: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"username": username}
        if password is not None:
            payload["password"] = password
        if private_key is not None:
            payload["private_key"] = private_key
        if passphrase:
            payload["passphrase"] = passphrase
        return self._request("POST", f"/sessions/{session_id}/files/open", json=payload)

    def list_session_files(self, session_id: str, path: str = "/") -> dict[str, Any]:
        return self._request("GET", f"/sessions/{session_id}/files", params={"path": path})

    def reserve_file_upload(
        self,
        session_id: str,
        remote_path: str,
        size_bytes: int,
        sha256: str,
    ) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/sessions/{session_id}/files/upload",
            json={"path": remote_path, "size_bytes": size_bytes, "sha256": sha256},
        )

    def upload_file_content(self, session_id: str, transfer_id: str, local_path: str) -> dict[str, Any]:
        file_path = Path(local_path)
        size = file_path.stat().st_size
        with file_path.open("rb") as handle:
            return self._request(
                "PUT",
                f"/sessions/{session_id}/files/transfers/{transfer_id}/upload-content",
                content=handle,
                headers={"Content-Length": str(size), "Content-Type": "application/octet-stream"},
            )

    def reserve_file_download(self, session_id: str, remote_path: str) -> dict[str, Any]:
        return self._request(
            "POST",
            f"/sessions/{session_id}/files/download",
            json={"path": remote_path},
        )

    def get_file_transfer(self, session_id: str, transfer_id: str) -> dict[str, Any]:
        return self._request("GET", f"/sessions/{session_id}/files/transfers/{transfer_id}")

    def wait_file_transfer(
        self,
        session_id: str,
        transfer_id: str,
        timeout: float = 900,
        poll: float = 1,
    ) -> dict[str, Any]:
        terminal = {"completed", "failed", "cancelled", "expired", "ready"}
        deadline = time.monotonic() + timeout
        while True:
            transfer = self.get_file_transfer(session_id, transfer_id)
            status = str(transfer.get("status", ""))
            if status in terminal:
                return transfer
            if time.monotonic() >= deadline:
                raise TargetHubError(408, "Timed out waiting for file transfer")
            time.sleep(poll)

    def get_file_transfer_content(self, session_id: str, transfer_id: str) -> bytes:
        return self._request_bytes(
            "GET",
            f"/sessions/{session_id}/files/transfers/{transfer_id}/content",
        )

    def close_file_session(self, session_id: str) -> dict[str, Any]:
        return self._request("POST", f"/sessions/{session_id}/files/close")

    # ------------------------------------------------------------------ artifacts

    def upload_artifact(self, path: str, description: str | None = None) -> dict[str, Any]:
        """Upload a firmware file to the server; returns its id and SHA-256."""
        with open(path, "rb") as handle:
            return self._request(
                "POST",
                "/artifacts",
                files={"file": (os.path.basename(path), handle, "application/octet-stream")},
                data={"description": description} if description else None,
            )

    def list_artifacts(self, mine: bool = False) -> list[dict[str, Any]]:
        return self._request("GET", "/artifacts", params={"mine": "true"} if mine else None)

    def get_artifact(self, artifact_id: str) -> dict[str, Any]:
        return self._request("GET", f"/artifacts/{artifact_id}")

    def delete_artifact(self, artifact_id: str) -> None:
        self._request("DELETE", f"/artifacts/{artifact_id}")

    # ------------------------------------------------------------------ transcripts

    def search_transcripts(
        self, text: str, days: int = 30, target: str | None = None, include_input: bool = False, all_users: bool = False
    ) -> dict[str, Any]:
        """Find sessions whose serial output contains ``text`` (case-insensitive)."""
        params: dict[str, Any] = {"q": text, "days": days}
        if target:
            params["target_id"] = self.find_target(target)["id"]
        if include_input:
            params["include_input"] = "true"
        if all_users:
            params["all_users"] = "true"
        return self._request("GET", "/transcripts/search", params=params)

    # ------------------------------------------------------------------ teams

    def my_teams(self) -> list[str]:
        """Names of the teams you belong to."""
        return self._request("GET", "/teams/mine")

    def list_teams(self) -> list[dict[str, Any]]:
        """All teams with members and restricted boards (admin)."""
        return self._request("GET", "/teams")

    # ------------------------------------------------------------------ reports (admin)

    def usage_report(self, days: int = 30) -> dict[str, Any]:
        """Utilisation per target and tag, idle reservations, per-user hours and waitlist times."""
        end = datetime.now(UTC)
        return self._request(
            "GET", "/reports/usage", params={"from": _iso(end - timedelta(days=days)), "to": _iso(end)}
        )

    def usage_report_csv(self, kind: str = "targets", days: int = 30) -> str:
        end = datetime.now(UTC)
        return self._request(
            "GET",
            "/reports/usage.csv",
            params={"kind": kind, "from": _iso(end - timedelta(days=days)), "to": _iso(end)},
            raw=True,
        )

    # ------------------------------------------------------------------ notifications

    def notifications(self, unread: bool = False) -> list[dict[str, Any]]:
        return self._request("GET", "/notifications", params={"unread": "true"} if unread else None)

    def mark_notifications_read(self, notification_id: str | None = None) -> dict[str, int]:
        params = {"id": notification_id} if notification_id else None
        return self._request("POST", "/notifications/read", params=params)

    # ------------------------------------------------------------------ health checks

    def get_health_check(self, target_id: str) -> dict[str, Any]:
        return self._request("GET", f"/targets/{target_id}/health-check")

    def health_check_results(self, target_id: str, limit: int = 20) -> list[dict[str, Any]]:
        return self._request("GET", f"/targets/{target_id}/health-check/results", params={"limit": limit})

    def run_health_check(self, target_id: str) -> dict[str, Any]:
        return self._request("POST", f"/targets/{target_id}/health-check/run")

    # ------------------------------------------------------------------ admin

    def system_overview(
        self,
        *,
        severity: str = "all",
        issues_limit: int = 50,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/system/overview",
            params={"severity": severity, "issues_limit": issues_limit},
        )

    def system_overview_csv(self, *, severity: str = "all") -> str:
        return self._request("GET", "/system/overview.csv", params={"severity": severity}, raw=True)

    def system_issues(
        self,
        *,
        severity: str = "all",
        offset: int = 0,
        limit: int = 100,
    ) -> dict[str, Any]:
        return self._request(
            "GET",
            "/system/issues",
            params={"severity": severity, "offset": offset, "limit": limit},
        )

    def list_agents(self) -> list[dict[str, Any]]:
        return self._request("GET", "/agents")

    def create_enrollment(self, agent_name: str) -> dict[str, Any]:
        return self._request("POST", "/agents/enrollments", json={"agent_name": agent_name})

    def audit(self, **filters: str | int) -> list[dict[str, Any]]:
        return self._request("GET", "/audit", params=filters)
