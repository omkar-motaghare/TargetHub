from __future__ import annotations

import base64
import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import anyio
from starlette.concurrency import run_in_threadpool

from app.core.exceptions import ConflictResource, ResourceNotFound
from app.models.agent_operation import AgentOperation
from app.providers import registry
from app.repositories.agent_operation_repository import AgentOperationRepository
from app.repositories.agent_repository import AgentRepository
from app.repositories.session_repository import SessionRepository
from app.services.operation_signals import (
    FALLBACK_INTERVAL_SECONDS,
    agent_key,
    operation_key,
    signals,
)
from app.services.terminal_auth_service import TerminalAuthService

SERIAL_OPERATION_ALLOWLIST = ("open", "read", "write", "close")
DEPLOY_OPERATION_ALLOWLIST = ("deploy", "status")
TUNNEL_OPERATION_ALLOWLIST = ("open", "read", "write", "close")
TERMINAL_OPERATION_ALLOWLIST = ("open", "read", "write", "resize", "close")
FTP_OPERATION_ALLOWLIST = ("open", "list", "upload", "download", "close")
SFTP_OPERATION_ALLOWLIST = ("open", "list", "upload", "download", "close")
AGENT_OPERATION_ALLOWLISTS = {
    "serial": SERIAL_OPERATION_ALLOWLIST,
    "deploy": DEPLOY_OPERATION_ALLOWLIST,
    "tunnel": TUNNEL_OPERATION_ALLOWLIST,
    "terminal": TERMINAL_OPERATION_ALLOWLIST,
    "ftp": FTP_OPERATION_ALLOWLIST,
    "sftp": SFTP_OPERATION_ALLOWLIST,
}
ALL_AGENT_OPERATIONS = sorted({op for ops in AGENT_OPERATION_ALLOWLISTS.values() for op in ops})
# Long-running families get a larger wait/lease window than the serial default.
FAMILY_TIMEOUT_FLOOR_SECONDS = {"deploy": 600.0, "ftp": 600.0, "sftp": 600.0}
PENDING_EXPIRY_SECONDS = 900
TERMINAL_STATUSES = {"completed", "failed", "cancelled", "timed_out"}
# Serial reads may block on the Agent for up to this long waiting for data.
MAX_SERIAL_READ_WAIT_MS = 5000
TUNNEL_MAX_B64_CHARS = 87384  # 64 KiB of data, base64 encoded
SHA256_HEX_LENGTH = 64
DEFAULT_OPERATION_TIMEOUT_SECONDS = float(os.getenv("TARGETHUB_AGENT_OPERATION_TIMEOUT_SECONDS", "12"))
DEFAULT_POLL_INTERVAL_SECONDS = float(os.getenv("TARGETHUB_AGENT_OPERATION_POLL_INTERVAL_SECONDS", "0.1"))


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AgentOperationService:
    def __init__(
        self,
        operation_repository: AgentOperationRepository,
        session_repository: SessionRepository,
        agent_repository: AgentRepository,
        *,
        operation_timeout_seconds: float = DEFAULT_OPERATION_TIMEOUT_SECONDS,
        poll_interval_seconds: float = DEFAULT_POLL_INTERVAL_SECONDS,
    ):
        self.operation_repository = operation_repository
        self.session_repository = session_repository
        self.agent_repository = agent_repository
        self.operation_timeout_seconds = max(1.0, float(operation_timeout_seconds))
        self.poll_interval_seconds = max(0.05, float(poll_interval_seconds))

    @staticmethod
    def serial_operations() -> list[str]:
        return list(SERIAL_OPERATION_ALLOWLIST)

    @staticmethod
    def family_for(capability_type: str) -> str | None:
        if capability_type in {"ssh", "telnet"}:
            return "terminal"
        family = registry.CAPABILITY_PROVIDERS.get(capability_type)
        return family if family in AGENT_OPERATION_ALLOWLISTS else None

    @classmethod
    def operations_for_family(cls, capability_type: str) -> list[str]:
        family = cls.family_for(capability_type)
        return list(AGENT_OPERATION_ALLOWLISTS[family]) if family else []

    @classmethod
    def uses_agent_transport(cls, session) -> bool:
        return (
            cls.family_for(session.capability_type) is not None
            and bool(session.agent_id)
            and bool(session.resource_id)
        )

    def timeout_for(self, capability_type: str) -> float:
        family = self.family_for(capability_type) or ""
        return max(self.operation_timeout_seconds, FAMILY_TIMEOUT_FLOOR_SECONDS.get(family, 0.0))

    def submit_for_session(
        self,
        *,
        session,
        user_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
        detached: bool = False,
        operation_id: str | None = None,
        notify: bool = True,
        commit: bool = True,
    ) -> AgentOperation:
        """Validate and queue an operation for the session's Agent; does not wait."""
        family = self.family_for(session.capability_type)
        if family is None:
            raise ConflictResource(
                f"Agent operation transport does not support '{session.capability_type}' sessions"
            )
        if not session.agent_id or not session.resource_id:
            raise ConflictResource("Session is missing Agent/resource binding")

        normalized_operation = operation.strip().lower()
        if normalized_operation not in AGENT_OPERATION_ALLOWLISTS[family]:
            raise ConflictResource(
                f"Operation '{operation}' is not supported by capability '{session.capability_type}'"
            )

        resource = self.agent_repository.get_resource(session.resource_id)
        if resource is None:
            raise ResourceNotFound("Agent resource", session.resource_id)
        if resource.agent_id != session.agent_id:
            raise ConflictResource("Session resource binding no longer matches the configured Agent")
        if not resource.available:
            raise ConflictResource("Configured Agent resource is unavailable")

        entry = AgentOperation(
            id=operation_id,
            agent_id=session.agent_id,
            session_id=session.id,
            resource_id=session.resource_id,
            resource_key=resource.resource_key,
            resource_type=resource.resource_type,
            resource_metadata=resource.resource_metadata or {},
            operation=normalized_operation,
            params=self._sanitize_params(family, normalized_operation, params or {}),
            status="pending",
            requested_by=user_id,
            detached=detached,
        )
        queued = (
            self.operation_repository.create(entry)
            if commit
            else self.operation_repository.create(entry, commit=False)
        )
        if notify:
            signals.notify(agent_key(session.agent_id))
        return queued

    def submit_terminal_open_for_session(
        self,
        *,
        session,
        user_id: str,
        cols: int,
        rows: int,
        generation: int,
        auth: dict[str, Any] | None,
        auth_mode: str = "preauth",
    ) -> AgentOperation:
        if session.capability_type not in {"ssh", "telnet"}:
            raise ConflictResource("Terminal open requires an SSH or Telnet capability")
        envelope = TerminalAuthService.seal(
            agent_id=session.agent_id,
            session_id=session.id,
            resource_id=session.resource_id,
            protocol=session.capability_type,
            auth=auth,
        )
        params: dict[str, Any] = {
            "transport": "terminal",
            "protocol": session.capability_type,
            "cols": cols,
            "rows": rows,
            "generation": generation,
        }
        if session.capability_type == "ssh":
            params["auth_mode"] = auth_mode
        if envelope is not None:
            params["auth"] = envelope
        return self.submit_for_session(
            session=session,
            user_id=user_id,
            operation="open",
            params=params,
        )

    def submit_terminal_resume_for_session(
        self, *, session, user_id: str, cols: int, rows: int, generation: int
    ) -> AgentOperation:
        if session.capability_type not in {"ssh", "telnet"}:
            raise ConflictResource("Terminal resume requires an SSH or Telnet capability")
        return self.submit_for_session(
            session=session,
            user_id=user_id,
            operation="open",
            params={
                "transport": "terminal",
                "protocol": session.capability_type,
                "cols": cols,
                "rows": rows,
                "resume": True,
                "generation": generation,
            },
        )

    def execute_for_session(
        self,
        *,
        session,
        user_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Queue and synchronously wait (thread-blocking; prefer the async path in routes)."""
        queued = self.submit_for_session(
            session=session, user_id=user_id, operation=operation, params=params
        )
        family = self.family_for(session.capability_type) or "agent"
        return self._await_result(queued.id, self.timeout_for(session.capability_type), family)

    async def execute_for_session_async(
        self,
        *,
        session,
        user_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        queued = await run_in_threadpool(
            lambda: self.submit_for_session(
                session=session, user_id=user_id, operation=operation, params=params
            )
        )
        family = self.family_for(session.capability_type) or "agent"
        return await self.await_result_async(
            queued.id, self.timeout_for(session.capability_type), family
        )

    async def consume_terminal_for_session_async(
        self,
        *,
        session,
        user_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
        auth: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        generation = (
            await run_in_threadpool(
                self.session_repository.reserve_terminal_generation,
                session.id,
            )
            if operation == "open"
            else None
        )
        queued = await run_in_threadpool(
            lambda: (
                self.submit_terminal_open_for_session(
                    session=session,
                    user_id=user_id,
                    cols=int((params or {}).get("cols", 80)),
                    rows=int((params or {}).get("rows", 24)),
                    generation=generation,
                    auth=auth,
                    auth_mode=str((params or {}).get("auth_mode") or "preauth"),
                )
                if operation == "open" and not (params or {}).get("resume")
                else self.submit_terminal_resume_for_session(
                    session=session,
                    user_id=user_id,
                    cols=int((params or {}).get("cols", 80)),
                    rows=int((params or {}).get("rows", 24)),
                    generation=generation,
                )
                if operation == "open"
                else self.submit_for_session(
                    session=session,
                    user_id=user_id,
                    operation=operation,
                    params=params,
                )
            )
        )
        try:
            result = await self.await_result_async(
                queued.id,
                self.timeout_for(session.capability_type),
                "terminal",
            )
            if generation is not None:
                result = {
                    **result,
                    "data": {**(result.get("data") or {}), "generation": generation},
                }
            return result
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(
                    self.operation_repository.clear_terminal_payload, queued.id
                )

    def execute_serial(
        self,
        *,
        session,
        user_id: str,
        operation: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if session.capability_type != "serial":
            raise ConflictResource("Agent operation transport only supports serial sessions")
        return self.execute_for_session(
            session=session, user_id=user_id, operation=operation, params=params
        )

    def try_claim(self, *, agent_id: str, lease_seconds: int) -> AgentOperation | None:
        """Claim the next runnable operation for an Agent, if any (single attempt)."""
        lease_delta = timedelta(seconds=max(5, lease_seconds))
        while True:
            now = datetime.now(UTC)
            self.operation_repository.expire_stale(
                agent_id=agent_id,
                now=now,
                pending_before=now - timedelta(seconds=PENDING_EXPIRY_SECONDS),
            )
            operation = self.operation_repository.claim_next(
                agent_id=agent_id,
                now=now,
                lease_expires_at=now + lease_delta,
                allowed_operations=ALL_AGENT_OPERATIONS,
            )
            if operation is None:
                return None
            if self._is_operation_session_valid(operation, now):
                floor = FAMILY_TIMEOUT_FLOOR_SECONDS.get(self.family_for(operation.resource_type) or "", 0.0)
                if floor and (
                    operation.lease_expires_at is None
                    or _as_utc(operation.lease_expires_at) < now + timedelta(seconds=floor)
                ):
                    operation.lease_expires_at = now + timedelta(seconds=floor)
                    self.operation_repository.save(operation)
                session = self.session_repository.get(operation.session_id)
                if (
                    session is not None
                    and session.capability_type == "ssh"
                    and operation.operation == "open"
                    and not (operation.params or {}).get("resume")
                ):
                    params = dict(operation.params or {})
                    if "auth" not in params:
                        self._cancel_operation(
                            operation,
                            "SSH authentication was already consumed; reconnect is required",
                        )
                        continue
                if (
                    session is not None
                    and session.capability_type in {"ftp", "sftp"}
                    and operation.operation == "open"
                    and "auth" not in (operation.params or {})
                    and not getattr(operation, "_one_time_auth_consumed", False)
                ):
                    self._cancel_operation(
                        operation,
                        "File authentication was already consumed; reconnect is required",
                    )
                    continue
                return operation
            self._cancel_operation(operation, "Session is no longer active for this operation")

    def poll_for_agent(
        self,
        *,
        agent_id: str,
        wait_seconds: int,
        lease_seconds: int,
    ) -> AgentOperation | None:
        deadline = time.monotonic() + max(0, wait_seconds)
        while True:
            operation = self.try_claim(agent_id=agent_id, lease_seconds=lease_seconds)
            if operation is not None:
                return operation
            if time.monotonic() >= deadline:
                return None
            time.sleep(self.poll_interval_seconds)

    async def poll_for_agent_async(
        self,
        *,
        agent_id: str,
        wait_seconds: int,
        lease_seconds: int,
    ) -> AgentOperation | None:
        """Long-poll without holding a worker thread between database checks."""
        deadline = time.monotonic() + max(0, wait_seconds)
        async with signals.listen(agent_key(agent_id)) as listener:
            while True:
                operation = await run_in_threadpool(
                    lambda: self.try_claim(agent_id=agent_id, lease_seconds=lease_seconds)
                )
                if operation is not None:
                    return operation
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                await listener.wait(min(FALLBACK_INTERVAL_SECONDS * 2, remaining))

    def complete_for_agent(
        self,
        *,
        agent_id: str,
        operation_id: str,
        success: bool,
        message: str,
        data: dict[str, Any] | None,
    ) -> AgentOperation:
        operation = self.operation_repository.get(operation_id)
        if operation is None:
            raise ResourceNotFound("Agent operation", operation_id)
        if operation.agent_id != agent_id:
            raise ConflictResource("Operation does not belong to this Agent")
        if operation.status not in {"pending", "in_progress"}:
            raise ConflictResource("Operation is already completed")

        operation.status = "completed" if success else "failed"
        operation.detail = message
        operation.result_data = data or {}
        operation.completed_at = datetime.now(UTC)
        operation.lease_expires_at = None
        session = self.session_repository.get(operation.session_id)
        if session is not None and session.capability_type in {
            "ssh",
            "telnet",
            "ftp",
            "sftp",
        }:
            operation.params = {}
        saved = self.operation_repository.save(operation)
        transfer = None
        if session is not None and session.capability_type in {"ftp", "sftp"}:
            from app.services.file_transfer_service import FileTransferService

            transfer = FileTransferService(self.operation_repository.db).for_operation(saved.id)
            if transfer is not None:
                FileTransferService(self.operation_repository.db).operation_completed(
                    transfer, success=success, data=data or {}
                )
        signals.notify(operation_key(saved.id))
        return saved

    def get_for_session(self, session_id: str, operation_id: str) -> dict[str, Any]:
        operation = self.operation_repository.get(operation_id)
        if operation is None or operation.session_id != session_id:
            raise ResourceNotFound("Agent operation", operation_id)
        session = self.session_repository.get(session_id)
        if session is None:
            raise ResourceNotFound("Session", session_id)
        return self.describe(operation, capability_type=session.capability_type)

    @staticmethod
    def describe(operation: AgentOperation, *, capability_type: str) -> dict[str, Any]:
        terminal = capability_type in {"ssh", "telnet"}
        if terminal:
            message = {
                "pending": "Terminal operation queued",
                "in_progress": "Terminal operation in progress",
                "completed": "Terminal operation completed",
                "failed": "Terminal operation failed",
                "cancelled": "Terminal operation cancelled",
                "timed_out": "Terminal operation timed out",
            }.get(operation.status, "Terminal operation updated")
        else:
            message = operation.detail
        return {
            "operation_id": operation.id,
            "operation": operation.operation,
            "status": operation.status,
            "message": message,
            "data": {} if terminal else operation.result_data or {},
            "requested_at": operation.requested_at,
            "completed_at": operation.completed_at,
        }

    @classmethod
    def _sanitize_params(cls, family: str, operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if family == "serial":
            return cls._sanitize_serial_params(operation, params)
        if family == "tunnel":
            return {"transport": "raw", **cls._sanitize_tunnel_params(operation, params)}
        if family == "terminal":
            return cls._sanitize_terminal_params(operation, params)
        if family in {"ftp", "sftp"}:
            return cls._sanitize_file_params(operation, params)
        if family == "deploy" and operation == "deploy":
            url = params.get("url")
            digest = params.get("sha256")
            if not isinstance(url, str) or not url.startswith(("https://", "http://")) or len(url) > 2048:
                raise ConflictResource("Deploy requires an http(s) artifact 'url'")
            if (
                not isinstance(digest, str)
                or len(digest) != SHA256_HEX_LENGTH
                or any(char not in "0123456789abcdefABCDEF" for char in digest)
            ):
                raise ConflictResource("Deploy requires a 64-character hex 'sha256'")
            return {"url": url, "sha256": digest.lower()}
        return {}

    @staticmethod
    def _sanitize_file_params(operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if operation == "open":
            auth = params.get("auth")
            if (
                params.get("transport") != "file"
                or not isinstance(auth, dict)
                or set(auth) != {"v", "nonce_b64", "ciphertext_b64"}
                or str(auth.get("v")) != "1"
            ):
                raise ConflictResource("File open has invalid authentication metadata")
            if set(params) != {"transport", "auth"}:
                raise ConflictResource("File open has unsupported fields")
            return {"transport": "file", "auth": auth}
        if operation == "list":
            path = AgentOperationService._file_path(params.get("path"))
            if set(params) != {"path"}:
                raise ConflictResource("File list has unsupported fields")
            return {"path": path}
        if operation == "upload":
            if set(params) != {"path", "source_url", "size_bytes", "sha256"}:
                raise ConflictResource("File upload has unsupported fields")
            return {
                "path": AgentOperationService._file_path(params.get("path")),
                "source_url": AgentOperationService._http_url(params.get("source_url")),
                "size_bytes": AgentOperationService._transfer_size(params.get("size_bytes")),
                "sha256": AgentOperationService._sha256(params.get("sha256")),
            }
        if operation == "download":
            if set(params) != {"path", "sink_url"}:
                raise ConflictResource("File download has unsupported fields")
            return {
                "path": AgentOperationService._file_path(params.get("path")),
                "sink_url": AgentOperationService._http_url(params.get("sink_url")),
            }
        if operation == "close":
            if set(params) - {"cleanup"}:
                raise ConflictResource("File close has unsupported fields")
            return {"cleanup": True} if params.get("cleanup") else {}
        raise ConflictResource(f"Unsupported file operation '{operation}'")

    @staticmethod
    def _file_path(value: Any) -> str:
        from app.schemas.file_transfer import validate_file_path

        if not isinstance(value, str) or len(value) > 4096:
            raise ConflictResource("File operation path is invalid")
        try:
            return validate_file_path(value)
        except ValueError as exc:
            raise ConflictResource(str(exc)) from exc

    @staticmethod
    def _http_url(value: Any) -> str:
        if (
            not isinstance(value, str)
            or not value.startswith(("https://", "http://"))
            or len(value) > 2048
        ):
            raise ConflictResource("File transfer requires a bounded http(s) URL")
        return value

    @staticmethod
    def _transfer_size(value: Any) -> int:
        if isinstance(value, bool):
            raise ConflictResource("File transfer size must be an integer")
        try:
            size = int(value)
        except (TypeError, ValueError) as exc:
            raise ConflictResource("File transfer size must be an integer") from exc
        if size < 0 or size > 2**63 - 1:
            raise ConflictResource("File transfer size is out of range")
        return size

    @staticmethod
    def _sha256(value: Any) -> str:
        if (
            not isinstance(value, str)
            or len(value) != SHA256_HEX_LENGTH
            or any(character not in "0123456789abcdefABCDEF" for character in value)
        ):
            raise ConflictResource("File transfer requires a 64-character hex sha256")
        return value.lower()

    @staticmethod
    def _sanitize_tunnel_params(operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if operation in {"open", "close"}:
            return {}
        if operation == "read":
            return AgentOperationService._sanitize_serial_params("read", params)
        encoded = params.get("data_b64", "")
        if not isinstance(encoded, str) or len(encoded) > TUNNEL_MAX_B64_CHARS:
            raise ConflictResource("Tunnel write needs base64 'data_b64' of at most 64 KiB")
        try:
            base64.b64decode(encoded, validate=True)
        except ValueError as exc:
            raise ConflictResource("Tunnel write 'data_b64' is not valid base64") from exc
        return {"data_b64": encoded}

    @staticmethod
    def _sanitize_terminal_params(operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if operation == "open":
            if params.get("transport") != "terminal" or params.get("protocol") not in {
                "ssh",
                "telnet",
            }:
                raise ConflictResource("Terminal open has invalid transport metadata")
            cols = AgentOperationService._terminal_dimension(params.get("cols"), 1, 500, "cols")
            rows = AgentOperationService._terminal_dimension(params.get("rows"), 1, 200, "rows")
            result: dict[str, Any] = {
                "transport": "terminal",
                "protocol": params["protocol"],
                "cols": cols,
                "rows": rows,
                "generation": AgentOperationService._terminal_generation(
                    params.get("generation")
                ),
            }
            auth = params.get("auth")
            resume = bool(params.get("resume", False))
            auth_mode = str(params.get("auth_mode") or "preauth")
            if set(params) not in (
                {"transport", "protocol", "cols", "rows", "generation"},
                {"transport", "protocol", "cols", "rows", "generation", "auth"},
                {"transport", "protocol", "cols", "rows", "generation", "resume"},
                {"transport", "protocol", "cols", "rows", "generation", "auth_mode"},
                {"transport", "protocol", "cols", "rows", "generation", "auth", "auth_mode"},
            ):
                raise ConflictResource("Terminal open has unsupported fields")
            if resume:
                result["resume"] = True
            elif params["protocol"] == "ssh":
                if auth_mode not in {"preauth", "prompt"}:
                    raise ConflictResource("Terminal auth_mode must be preauth or prompt")
                result["auth_mode"] = auth_mode
                if (
                    not isinstance(auth, dict)
                    or set(auth) != {"v", "nonce_b64", "ciphertext_b64"}
                    or auth.get("v") != "1"
                ):
                    raise ConflictResource("Terminal open has invalid auth envelope")
                result["auth"] = auth
            elif auth is not None:
                raise ConflictResource("Telnet open must not include auth")
            return result
        if operation in {"read", "close"}:
            sanitized = (
                AgentOperationService._sanitize_serial_params(operation, params)
                if operation == "read"
                else {}
            )
            if operation == "close":
                sanitized = {"cleanup": True} if params.get("cleanup") else {}
                if not params.get("cleanup"):
                    sanitized["generation"] = AgentOperationService._terminal_generation(
                        params.get("generation")
                    )
                if "grace_seconds" in params:
                    try:
                        grace = float(params["grace_seconds"])
                    except (TypeError, ValueError) as exc:
                        raise ConflictResource(
                            "Terminal close grace_seconds must be numeric"
                        ) from exc
                    if not 1 <= grace <= 60:
                        raise ConflictResource(
                            "Terminal close grace_seconds must be between 1 and 60"
                        )
                    sanitized["grace_seconds"] = grace
                if set(params) - {"transport", "cleanup", "generation", "grace_seconds"}:
                    raise ConflictResource("Terminal close has unsupported fields")
            else:
                sanitized["generation"] = AgentOperationService._terminal_generation(
                    params.get("generation")
                )
            return {"transport": "terminal", **sanitized}
        if operation == "write":
            raw = AgentOperationService._sanitize_tunnel_params("write", params)
            raw["generation"] = AgentOperationService._terminal_generation(
                params.get("generation")
            )
            return {"transport": "terminal", **raw}
        if operation == "resize":
            return {
                "transport": "terminal",
                "generation": AgentOperationService._terminal_generation(
                    params.get("generation")
                ),
                "cols": AgentOperationService._terminal_dimension(
                    params.get("cols"), 1, 500, "cols"
                ),
                "rows": AgentOperationService._terminal_dimension(
                    params.get("rows"), 1, 200, "rows"
                ),
            }
        raise ConflictResource(f"Unsupported terminal operation '{operation}'")

    @staticmethod
    def _terminal_dimension(value, minimum: int, maximum: int, name: str) -> int:
        try:
            dimension = int(value)
        except (TypeError, ValueError) as exc:
            raise ConflictResource(f"Terminal {name} must be an integer") from exc
        if dimension < minimum or dimension > maximum:
            raise ConflictResource(f"Terminal {name} must be {minimum}-{maximum}")
        return dimension

    @staticmethod
    def _terminal_generation(value) -> int:
        if isinstance(value, bool):
            raise ConflictResource("Terminal generation must be a positive integer")
        try:
            generation = int(value)
        except (TypeError, ValueError) as exc:
            raise ConflictResource(
                "Terminal generation must be a positive integer"
            ) from exc
        if generation < 1 or generation > 2**63 - 1:
            raise ConflictResource("Terminal generation must be a positive integer")
        return generation

    @staticmethod
    def _sanitize_serial_params(operation: str, params: dict[str, Any]) -> dict[str, Any]:
        if operation in {"open", "close"}:
            return {}
        if operation == "read":
            try:
                size = int(params.get("size", 4096))
                wait_ms = int(params.get("wait_ms", 0))
            except (TypeError, ValueError) as exc:
                raise ConflictResource("Serial read size/wait_ms must be integers") from exc
            if size < 1 or size > 65536:
                raise ConflictResource("Serial read size must be between 1 and 65536")
            if wait_ms < 0 or wait_ms > MAX_SERIAL_READ_WAIT_MS:
                raise ConflictResource(
                    f"Serial read wait_ms must be between 0 and {MAX_SERIAL_READ_WAIT_MS}"
                )
            sanitized: dict[str, Any] = {"size": size}
            if wait_ms:
                sanitized["wait_ms"] = wait_ms
            return sanitized
        if operation == "write":
            text = params.get("text", "")
            if not isinstance(text, str):
                raise ConflictResource("Serial write text must be a string")
            if len(text) > 65536:
                raise ConflictResource("Serial write payload exceeds 65536 characters")
            return {"text": text}
        raise ConflictResource(f"Unsupported serial operation '{operation}'")

    @staticmethod
    def _outcome(operation: AgentOperation | None, operation_id: str) -> dict[str, Any] | None:
        """Return the result for a finished operation, raise on failure, None if still running."""
        if operation is None:
            raise ResourceNotFound("Agent operation", operation_id)
        if operation.status == "completed":
            return {"message": operation.detail or "ok", "data": operation.result_data or {}}
        if operation.status in {"failed", "cancelled", "timed_out"}:
            raise ConflictResource(operation.detail or "Agent operation failed")
        return None

    def _time_out(self, operation_id: str, family: str) -> None:
        operation = self.operation_repository.get(operation_id)
        if operation is not None and operation.status in {"pending", "in_progress"}:
            operation.status = "timed_out"
            operation.detail = "Agent did not complete the operation in time"
            operation.completed_at = datetime.now(UTC)
            operation.lease_expires_at = None
            session = self.session_repository.get(operation.session_id)
            if session is not None and session.capability_type in {
                "ssh",
                "telnet",
                "ftp",
                "sftp",
            }:
                operation.params = {}
                operation.result_data = {}
            self.operation_repository.save(operation)
            if session is not None and session.capability_type in {"ftp", "sftp"}:
                from app.services.file_transfer_service import FileTransferService

                service = FileTransferService(self.operation_repository.db)
                transfer = service.for_operation(operation_id)
                if transfer is not None:
                    service.operation_completed(transfer, success=False, data={})
        raise ConflictResource(
            f"Agent did not complete {family} operation in time; Agent may be offline or disconnected"
        )

    def _snapshot(self, operation_id: str):
        snapshot = getattr(self.operation_repository, "snapshot", None)
        return snapshot(operation_id) if snapshot else self.operation_repository.get(operation_id)

    def _await_result(self, operation_id: str, timeout: float, family: str) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            outcome = self._outcome(self._snapshot(operation_id), operation_id)
            if outcome is not None:
                return outcome
            time.sleep(self.poll_interval_seconds)
        self._time_out(operation_id, family)
        raise AssertionError("unreachable")  # pragma: no cover

    async def await_result_async(self, operation_id: str, timeout: float, family: str) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        async with signals.listen(operation_key(operation_id)) as listener:
            while True:
                operation = await run_in_threadpool(self._snapshot, operation_id)
                outcome = self._outcome(operation, operation_id)
                if outcome is not None:
                    return outcome
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                await listener.wait(min(FALLBACK_INTERVAL_SECONDS, remaining))
        await run_in_threadpool(self._time_out, operation_id, family)
        raise AssertionError("unreachable")  # pragma: no cover

    def _is_operation_session_valid(self, operation: AgentOperation, now: datetime) -> bool:
        session = self.session_repository.get(operation.session_id)
        if session is None:
            return False
        if operation.operation == "close" and (operation.params or {}).get("cleanup"):
            # Releasing hardware for an ended session is always allowed.
            return session.agent_id == operation.agent_id and session.resource_id == operation.resource_id
        if session.status != "active":
            return False
        if _as_utc(session.expires_at) <= now:
            return False
        if self.family_for(session.capability_type) is None:
            return False
        if session.agent_id != operation.agent_id:
            return False
        if session.resource_id != operation.resource_id:
            return False
        return True

    def _cancel_operation(self, operation: AgentOperation, detail: str) -> AgentOperation:
        operation.status = "cancelled"
        operation.detail = detail
        operation.completed_at = datetime.now(UTC)
        operation.lease_expires_at = None
        session = self.session_repository.get(operation.session_id)
        if session is not None and session.capability_type in {
            "ssh",
            "telnet",
            "ftp",
            "sftp",
        }:
            operation.params = {}
            operation.result_data = {}
        saved = self.operation_repository.save(operation)
        if session is not None and session.capability_type in {"ftp", "sftp"}:
            from app.services.file_transfer_service import FileTransferService

            service = FileTransferService(self.operation_repository.db)
            transfer = service.for_operation(operation.id)
            if transfer is not None:
                service.operation_completed(transfer, success=False, data={})
        return saved
