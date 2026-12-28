# Architecture overview

```text
 Browser UI (React) · VS Code extension · targethub CLI / Python SDK · CI jobs
                       │ HTTPS: REST /api/v1, WebSocket /api/v1/sessions/{id}/serial/ws
 ┌─────────────────────┴───────────────────────────────────────────────────────────┐
 │ TargetHub server (FastAPI, Gunicorn/Uvicorn workers)                             │
 │  auth & roles · targets & capabilities · reservations · waitlist · policy        │
 │  sessions · provider gateway · agent operation queue · notifications/webhooks   │
 │  audit · metrics · scheduler (expiry, warnings, waitlist, liveness, retention)  │
 └──────┬──────────────────────────────┬───────────────────────────────┬───────────┘
        │ SQL                           │ HTTP (server-hosted provider) │ long-poll (agents connect out)
   PostgreSQL / SQLite                DD power system            TargetHub agents (Linux / Pi / Windows)
                                                                     │ serial · deploy · TCP tunnels
                                                                 Embedded targets
```

## Core model

| Concept | Meaning |
| --- | --- |
| **Target** | A board: name, lab, inventory details and status (available/maintenance/retired) |
| **Capability** | Something you can do with a target: `serial`, `power`, `reset`, `deploy` or `tunnel`. Backed by an agent resource or the server-hosted DD provider. |
| **Reservation** | Exclusive ownership of a target for a time window. Overlaps are prevented under a per-target lock. |
| **Waitlist entry** | A queued request for a specific target; fulfilled automatically on release/expiry |
| **Session** | One capability of an owned reservation; all hardware operations go through a session |
| **Agent / resource** | An enrolled host and the hardware/configured resources it reports (serial ports, deploy commands and TCP tunnels) |
| **Agent operation** | A queued operation for an agent, leased atomically, with timeout and result |

## Request flow: power cycle via DD (no agent)

1. User opens a *power* session on their reservation → server checks ownership, window and binding.
2. `POST /sessions/{id}/execute {"operation": "cycle"}` → provider gateway builds the DD provider from
   `provider_config` and the API key from the server environment.
3. DD driver: OFF → poll status until confirmed → wait → ON → poll until confirmed. Result includes
   `confirmed`. Audit row and metrics recorded.

## Request flow: serial console via agent

1. The browser opens the WebSocket and authenticates with its access token in the first frame.
2. The server queues `open` for the agent that owns the bound resource; the agent's long-poll returns it
   immediately; the agent opens the port and starts a background reader (1 MiB buffer).
3. The socket's reader task queues `read` operations with `wait_ms` (long reads), forwards output to the
   browser and the transcript; keystrokes become `write` operations.
4. When the session ends, the server queues a cleanup `close`; the agent releases the port.

## Access control by embedded interface

All supported paths use the same gate: an active target reservation, an owned and unexpired session,
and an enabled capability bound to a specific Agent resource or server provider. Every WebSocket
read/write and queued operation rechecks that gate.

| Interface | TargetHub path | Session-time control |
| --- | --- | --- |
| USB-to-serial console | `serial/ws` → Agent serial runtime | Agent opens only a discovered/configured serial path; one session owns it at a time |
| Browser SSH/Telnet | `terminal/ws` → Agent Paramiko/Telnet runtime | Agent verifies local destination/pin; Hub persists a monotonic generation and only authorizes/relays |
| Raw SSH/Telnet/HTTP/GDB CLI | `tunnel/ws` → Agent fixed-host TCP socket | Hub/user cannot choose host or port; local Agent config is authoritative |
| SEGGER/OpenOCD debugger | Agent helper command → GDB TCP port → tunnel | Helper starts and stops with the session; no direct USB exposed to the user |
| DD power | Server DD provider | DD node/endpoint and API key are server configuration; operation is audited |
| Project update | Artifact link → Agent → local command | Checksum is verified before a fixed local command receives the temporary file |
| Modbus/CAN/I2C/SPI via USB-serial converter | Serial capability | Works when the converter presents a serial device |
| Native vendor USB device | Not implemented | Requires session-scoped USB/IP or a purpose-built Agent resource |
| Browser FTP/SFTP/file transfer | Not provided | Terminal scope is xterm input/output only |

Browser terminals terminate on the Agent beside the private network. The Hub never opens a target
socket or chooses a destination. Every operation rechecks reservation ownership, expiry, capability,
Agent and resource. Credentials and terminal bytes are transport-only.

This controls access **through TargetHub**. A board can additionally allow SSH, FTP, HTTP or management
traffic only from its dedicated Agent IP, while developers reach the service through a TargetHub
tunnel. That board-side allowlist is the cleanest way to make a board accept only the TargetHub path.

## Concurrency and reliability

- Operation claims and enrollment-token claims are conditional `UPDATE`s, so they are safe with several
  workers and on PostgreSQL or SQLite (WAL mode, busy timeout).
- Waiters are woken by in-process signals with a 250 ms database fallback, so multi-worker deployments stay correct.
- Agents run operations concurrently (default 8) but serialise deployment per resource.
- The scheduler runs in every worker; each step is idempotent and claims its rows.

## Security boundaries

See [Security](../operations/security.md). Hardware-affecting configuration (device paths, TCP
destinations and update commands) lives on agents; DD secrets live in the server environment; the API redacts
provider internals for non-admins.

## Technology

Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic 2, loguru · React 18, react-router 7, Vite 7,
xterm.js · PostgreSQL 15+ (SQLite for small/dev installs) · Docker Compose, optional Caddy for TLS.
Historical design notes are in [project journal](../project-journal/PROJECT_COMPLETION_PLAYBOOK.md).
