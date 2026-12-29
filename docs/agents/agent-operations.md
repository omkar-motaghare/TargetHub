# Agent protocol reference

How the server and agents talk. Useful when debugging, writing an alternative agent, or reviewing security.
For installation and configuration see the [agent guide](agent-guide.md).

## Transport

- The agent makes all connections (HTTPS to the server URL). The server never connects to an agent.
- Authentication: `Authorization: Bearer <agent credential>`. The credential is issued once at enrollment
  and the server stores only an HMAC of it.

## Endpoints

| Method and path | Purpose |
| --- | --- |
| `POST /api/v1/agents/enroll` | Exchange a one-time enrollment token for `agent_id` + credential |
| `POST /api/v1/agents/{id}/heartbeat` | Every `heartbeat_interval` s: hostname, agent version, platform, resource inventory |
| `POST /api/v1/agents/{id}/operations/poll` | Long-poll (up to `wait_seconds`) for the next operation; leases it to this agent |
| `POST /api/v1/agents/{id}/operations/{op}/complete` | Report `success`, `message`, `data` |
| `GET /api/v1/agents/{id}/config` | Admin: current desired version, apply state and profile catalog |
| `PUT /api/v1/agents/{id}/config` | Admin: publish an optimistic, immutable desired revision |
| `GET /api/v1/agents/{id}/config/versions` | Admin: bounded immutable config history |
| `POST /api/v1/agents/{id}/config/signing-key` | Agent credential: legacy migration key issuance |
| `POST /api/v1/agents/{id}/config/pull` | Agent credential: pull a newer signed envelope, or `config: null` |
| `POST /api/v1/agents/{id}/config/apply` | Agent credential: idempotently report `applied`, `failed` or `rolled_back` |
| `GET /api/v1/agent-file-transfers/{transfer}/source` | Agent: consume a bounded, verified upload source |
| `POST` + `PUT /api/v1/agent-file-transfers/{transfer}/sink` | Agent: reserve remote size, then stream a bounded download |

An agent is **online** while heartbeats arrive (offline after 45 s without one, configurable with
`TARGETHUB_AGENT_OFFLINE_AFTER_SECONDS`).

## Managed configuration

Publish payloads contain `expected_version` and:

```json
{
  "schema_version": 1,
  "resources": [
    {"resource_key":"tunnel:board-ssh","resource_type":"tunnel","display_name":"Board SSH",
     "metadata":{"host":"192.168.50.21","port":22,"protocol":"tcp"}},
    {"resource_key":"deploy:stm32","resource_type":"deploy","display_name":"STM32 flash",
     "metadata":{"profile_id":"flash-stm32"}}
  ]
}
```

Direct `tcp`, pinned `ssh`, `telnet`/GDB tunnels, strict FTP/SFTP destinations and matching profile IDs are accepted. Unknown fields, serial/power
types, commands, executables, shell text, URLs, environment values and centrally supplied credentials
are rejected. A stale `expected_version` returns 409; publishing the same body still creates a new
explicit version.

The Hub derives a 256-bit per-Agent key from `SECRET_KEY` using the domain-separated HMAC input
`targethub-agent-config-signing:v1:<agent-id>`. It returns the key only at enrollment or through the
credential-authenticated legacy issuance endpoint. JSON signature input is canonicalized with sorted
keys and compact UTF-8 separators, and binds `agent_id`, version, schema, config, digest and issuance
time. The Agent verifies with constant-time HMAC comparison; changing a byte or using another Agent's
key fails closed.

Heartbeats include only bounded `{profile_id, resource_type}` summaries. Required
`agent.config.publish`, `agent.config.apply` and `agent.config.signing_key.issue` audit events commit
atomically with the corresponding operation. Audit payloads contain no key, credential or desired
config body. Apply reports are idempotent by exact version/status/message, and `failed`/`rolled_back`
does not rewrite Hub history.

## Operations

A session operation becomes an `agent_operations` row bound to the session, agent and resource. Claims are
atomic, so an operation runs exactly once even with several server workers. Results wake the waiting API
request immediately.

| Resource type | Operations | Notes |
| --- | --- | --- |
| serial | `open`, `read` (`size`, `wait_ms` ≤ 5000), `write` (`text`), `close` | Reader thread buffers up to 1 MiB per port; a new session takes over a port from an ended one |
| deploy | `deploy` (`url`, `sha256`), `status` | Download, verify, run local command; may run detached (`wait=false` → HTTP 202) |
| ftp | `open`, `list`, `upload`, `download`, `close` | Passive-only control/data flow on a fixed allowlisted port range |
| sftp | `open`, `list`, `upload`, `download`, `close` | Pinned host key, root confinement and symlink rejection |

Validation happens twice: the server checks session ownership, expiry, capability binding and operation
allowlist; the agent checks the resource is in its local configuration or discovery and that the serial
path is allowed. Operations whose lease expires are timed out and reported as failed.

When a session ends, the server queues a `close` with `params.cleanup = true` so the port is released
even though the session is no longer active.

## Asynchronous operations (API clients)

`POST /api/v1/sessions/{id}/execute?wait=false` returns `202 {"operation_id": …}`.
Poll `GET /api/v1/sessions/{id}/operations/{operation_id}` until `status` is `completed`, `failed` or
`timed_out`. The SDK's `submit()` / `wait_operation()` and the web UI's deploy panel do this.

## Serial WebSocket

`/api/v1/sessions/{id}/serial/ws`. The first frame must be `{"type": "auth", "token": "<access or API token>"}`.
Then:

- server → client: `ready`, `output` (`data`), `notice`, `closed`, `pong`;
- client → server: `input` (`data`), `ping`.

Input and output are recorded in the session transcript (`GET /api/v1/sessions/{id}/serial/log`).

## Browser terminal WebSocket

`/api/v1/sessions/{id}/terminal/ws` accepts the token in its first text frame, followed by one
`connect` or `resume` control. Terminal input/output are binary frames; resize, ping and close are text
controls. Reads and writes are limited to 64 KiB, and resize to 500 columns by 200 rows.

SSH authentication is sealed with Agent-specific AES-256-GCM before queueing and bound to Agent,
session, resource and protocol. The Agent verifies the configured SHA-256 host-key pin before
authentication. Passwords, passphrases, keys, usernames, keystrokes and remote output are neither
persisted nor audited. Unexpected disconnects permit a 15-second resume without retaining/replaying
credentials. The raw `/sessions/{id}/tunnel/ws` protocol and CLI remain separate and unchanged.

The Hub persists a monotonic terminal generation on the session. Every terminal read, write, resize,
resume and close carries that generation; the Agent validates it under the same per-resource lifecycle
lock used for execution. Stale operations cannot terminate or mutate a newer resumed channel.

Terminal bytes are never included in FTP/SFTP operation results. Upload/download bytes stay in the shared
Hub spool or direct streaming callbacks and are never placed in `agent_operations.result_data`.

## Simulated resources

Resources with keys `sim://…` (or `metadata.simulated = true`) are served by the agent's built-in
virtual board. They use the same protocol and are meant for demos and tests.
