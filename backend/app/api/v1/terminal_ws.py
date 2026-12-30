"""Reservation-bound Agent SSH/Telnet terminal relay."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.api.dependencies import resolve_principal
from app.api.v1.serial_ws import (
    AUTH_TIMEOUT_SECONDS,
    READ_SIZE,
    _db_session,
    _drain,
    _send,
)
from app.core.exceptions import ConflictResource, ResourceNotFound

router = APIRouter(tags=["Sessions"])
MAX_FRAME_BYTES = 65536
RECONNECT_GRACE_SECONDS = 15.0
TERMINAL_READ_WAIT_MS = 250


def _dimensions(payload: dict[str, Any]) -> tuple[int, int]:
    try:
        cols = int(payload.get("cols", 0))
        rows = int(payload.get("rows", 0))
    except (TypeError, ValueError) as exc:
        raise ConflictResource("Terminal dimensions must be integers") from exc
    if not 1 <= cols <= 500 or not 1 <= rows <= 200:
        raise ConflictResource("Terminal dimensions are out of range")
    return cols, rows


def _safe_failure(code: int = 4409, detail: str | None = None) -> tuple[int, str]:
    if code == 4401:
        return 4401, "Authentication failed"
    if code == 4403:
        return 4403, "Session belongs to another user"
    message = str(detail or "").strip() or "Terminal is unavailable"
    return 4409, message


async def _close_socket(websocket: WebSocket, code: int, message: str) -> None:
    with contextlib.suppress(RuntimeError):
        await _send(websocket, {"type": "closed", "reason": message, "resumable": False})
        await websocket.close(code=code)


async def _queue_close_after_disconnect(
    websocket: WebSocket, session_id: str, username: str, generation: int
) -> None:
    from app.api.v1.sessions import build_gateway

    try:
        with _db_session(websocket) as db:
            gateway = build_gateway(db)
            await gateway._terminal_execute_async(
                session_id,
                username,
                "close",
                {
                    "transport": "terminal",
                    "grace_seconds": RECONNECT_GRACE_SECONDS,
                    "generation": generation,
                },
                detached=True,
            )
    except (ConflictResource, ResourceNotFound):
        pass


async def _initial_payload(websocket: WebSocket) -> dict[str, Any]:
    raw = await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
    value = json.loads(raw)
    if not isinstance(value, dict) or set(value) != {"type", "token"} or value.get("type") != "auth":
        raise ValueError("auth frame required")
    return value


async def _terminal_control(websocket: WebSocket) -> dict[str, Any]:
    raw = await asyncio.wait_for(websocket.receive_text(), timeout=AUTH_TIMEOUT_SECONDS)
    value = json.loads(raw)
    if not isinstance(value, dict) or value.get("type") not in {"connect", "resume"}:
        raise ValueError("connect or resume frame required")
    return value


def _validate_control_fields(control: dict[str, Any], protocol: str) -> None:
    kind = control.get("type")
    if kind == "resume":
        if set(control) != {"type", "cols", "rows"}:
            raise ConflictResource("Resume frame contains unsupported fields")
        return
    if kind != "connect":
        raise ConflictResource("Terminal connect frame contains unsupported fields")
    if protocol == "ssh":
        allowed = {
            frozenset({"type", "protocol", "cols", "rows", "username", "auth"}),
            frozenset({"type", "protocol", "cols", "rows", "username", "auth", "auth_mode"}),
            frozenset({"type", "protocol", "cols", "rows", "username", "auth_mode"}),
        }
        if frozenset(control) not in allowed:
            raise ConflictResource("Terminal connect frame contains unsupported fields")
    elif set(control) != {"type", "protocol", "cols", "rows"}:
        raise ConflictResource("Terminal connect frame contains unsupported fields")


@router.websocket("/sessions/{session_id}/terminal/ws")
async def terminal(websocket: WebSocket, session_id: str) -> None:
    from app.api.v1.sessions import build_gateway

    await websocket.accept()
    try:
        auth = await _initial_payload(websocket)
    except (TimeoutError, json.JSONDecodeError, WebSocketDisconnect, RuntimeError, ValueError):
        await _close_socket(websocket, 4401, "Authentication failed")
        return

    with _db_session(websocket) as reader_db, _db_session(websocket) as writer_db:
        token = str(auth.pop("token") or "")
        try:
            user = await run_in_threadpool(resolve_principal, reader_db, token)
        finally:
            token = ""
            auth.clear()
        if user is None:
            await _close_socket(websocket, 4401, "Authentication failed")
            return
        principal_username = user.username
        reader = build_gateway(reader_db)
        writer = build_gateway(writer_db)
        control: dict[str, Any] = {}
        terminal_auth: dict[str, Any] | None = None
        try:
            protocol = await run_in_threadpool(
                reader.terminal_protocol_for, session_id, principal_username
            )
            control = await _terminal_control(websocket)
            if control.get("type") == "connect" and control.get("protocol") != protocol:
                code, message = _safe_failure()
                await _close_socket(websocket, code, message)
                return
            _validate_control_fields(control, protocol)
            cols, rows = _dimensions(control)
            resume = control.get("type") == "resume"
            terminal_auth = control.get("auth")
            auth_mode = str(control.get("auth_mode") or "preauth")
            if not resume and protocol == "ssh":
                if auth_mode not in {"preauth", "prompt"}:
                    raise ConflictResource("SSH auth_mode is unsupported")
                if auth_mode == "prompt":
                    username = control.get("username")
                    if not isinstance(username, str) or not username:
                        raise ConflictResource("SSH username is required")
                    terminal_auth = {"username": username, "method": "prompt"}
                elif isinstance(terminal_auth, dict):
                    terminal_auth = {"username": control.get("username"), **terminal_auth}
                else:
                    terminal_auth = control
            open_result = await writer._terminal_execute_async(
                session_id,
                principal_username,
                "open",
                {
                    "transport": "terminal",
                    "cols": cols,
                    "rows": rows,
                    "resume": resume,
                    "auth_mode": auth_mode if protocol == "ssh" and not resume else "preauth",
                },
                auth=None
                if resume or protocol == "telnet"
                else terminal_auth,
            )
        except (ConflictResource, ResourceNotFound) as exc:
            text = str(exc)
            code = 4403 if "owner" in text.lower() or "another user" in text.lower() else 4409
            close_code, message = _safe_failure(code, text)
            await _close_socket(websocket, close_code, message)
            return
        except (TimeoutError, json.JSONDecodeError, WebSocketDisconnect, RuntimeError, ValueError):
            await _close_socket(websocket, 4409, "Terminal setup failed")
            return
        finally:
            control.clear()
            if terminal_auth is not None:
                terminal_auth.clear()

        ready_data = open_result.get("data") or {}
        connection_generation = int(ready_data["generation"])
        await _send(
            websocket,
            {
                "type": "ready",
                "session_id": session_id,
                "protocol": protocol,
                "host_key_sha256": ready_data.get("host_key_sha256"),
                "resumed": bool(ready_data.get("resumed") or resume),
                "awaiting_remote_login": bool(ready_data.get("awaiting_remote_login")),
            },
        )
        stop = asyncio.Event()
        db_calls: set[asyncio.Task] = set()
        explicit_close = False

        async def guarded(coro):
            task = asyncio.create_task(coro)
            db_calls.add(task)
            task.add_done_callback(db_calls.discard)
            return await asyncio.shield(task)

        async def _terminal_operation(
            gateway, operation: str, params: dict[str, Any]
        ) -> dict[str, Any]:
            return await guarded(
                gateway._terminal_execute_async(
                    session_id, principal_username, operation, params
                )
            )

        async def pump_output() -> None:
            while not stop.is_set():
                try:
                    result = await _terminal_operation(
                        reader,
                        "read",
                        {
                            "transport": "terminal",
                            "generation": connection_generation,
                            "size": READ_SIZE,
                            "wait_ms": TERMINAL_READ_WAIT_MS,
                        },
                    )
                except (ConflictResource, ResourceNotFound):
                    stop.set()
                    return
                payload = base64.b64decode(str((result.get("data") or {}).get("data_b64") or ""))
                if payload:
                    await websocket.send_bytes(payload)
                if (result.get("data") or {}).get("eof"):
                    await _send(
                        websocket,
                        {"type": "closed", "reason": "Remote terminal closed", "resumable": False},
                    )
                    stop.set()
                    return

        async def pump_input() -> None:
            nonlocal explicit_close
            while not stop.is_set():
                try:
                    message = await websocket.receive()
                except (WebSocketDisconnect, RuntimeError):
                    stop.set()
                    return
                if message.get("type") == "websocket.disconnect":
                    stop.set()
                    return
                raw = message.get("bytes")
                if raw is not None:
                    if len(raw) > MAX_FRAME_BYTES:
                        await _close_socket(websocket, 4409, "Terminal input is too large")
                        stop.set()
                        return
                    await _terminal_operation(
                        writer,
                        "write",
                        {
                            "transport": "terminal",
                            "generation": connection_generation,
                            "data_b64": base64.b64encode(raw).decode(),
                        },
                    )
                    continue
                text = message.get("text")
                if not text:
                    continue
                try:
                    control = json.loads(text)
                except json.JSONDecodeError:
                    continue
                kind = control.get("type")
                if kind == "ping":
                    await _send(websocket, {"type": "pong"})
                elif kind == "resize":
                    try:
                        cols, rows = _dimensions(control)
                    except ConflictResource:
                        continue
                    await _terminal_operation(
                        writer,
                        "resize",
                        {
                            "transport": "terminal",
                            "generation": connection_generation,
                            "cols": cols,
                            "rows": rows,
                        },
                    )
                elif kind == "close":
                    await _terminal_operation(
                        writer,
                        "close",
                        {
                            "transport": "terminal",
                            "generation": connection_generation,
                        },
                    )
                    explicit_close = True
                    await _send(
                        websocket,
                        {"type": "closed", "reason": "Disconnected", "resumable": False},
                    )
                    stop.set()
                    return

        output_task = asyncio.create_task(pump_output())
        input_task = asyncio.create_task(pump_input())
        try:
            await asyncio.wait({output_task, input_task}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.set()
            await _drain((output_task, input_task), set(db_calls), session_id)
            if not explicit_close:
                await _queue_close_after_disconnect(
                    websocket,
                    session_id,
                    principal_username,
                    connection_generation,
                )
            with contextlib.suppress(BaseException):
                await websocket.close()
