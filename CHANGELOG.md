# Changelog

## Unreleased

### Changed
- Target tags and reserve-any-by-tag flows were removed. Waitlists and reports now operate on explicit targets.
- Power capabilities are DD-only; Agent GPIO and generic HTTP power controllers are no longer supported.
- Provider demonstration modes and built-in Agent virtual serial resources were removed. Existing
  legacy capabilities and Agent resources are cleaned by migration; only real Agent, DD, HTTP bridge,
  or plugin-backed paths can execute.

### Added
- Browser SSH and Telnet terminals: Agent-terminated Paramiko/IAC sessions over a
  session-authorized WSS relay, xterm credential UI, pinned SSH host keys, sealed
  one-time AES-GCM authentication envelopes, bounded resume and resize. Terminal
  bytes and credentials are not persisted or audited. Raw CLI TCP tunnels remain
  unchanged; browser FTP, SFTP and file transfer are not provided.
- Centralized Agent configuration: immutable signed desired revisions for approved direct TCP tunnels
  and deploy/tunnel profile IDs, crash-safe Agent apply, durable audit, heartbeat profile summaries and
  a structured Admin editor. No Hub-managed command, secret, arbitrary host, serial or power control.
- Production install hardening: loopback-safe default API binding, explicit Caddy HTTPS domain flow on
  Linux and Windows, and installer tests that use fake Docker/sudo commands rather than host privileges.
- PostgreSQL backup preflight and transactional restore checks, including a live backup/mutate/restore CI
  round trip. Release publishing is quality-gated, checks version consistency, and no longer moves `latest`.
- **Firmware artifacts**: upload a firmware image once (`POST /api/v1/artifacts`, `targethub artifact upload`,
  `targethub deploy --file`) and deploy it by id. Agents download through HMAC-signed, expiring links and verify
  the stored SHA-256. New settings `ARTIFACT_DIR`, `ARTIFACT_MAX_BYTES`, `ARTIFACT_URL_TTL_SECONDS`; the Docker
  stack mounts an `artifacts` volume.
- **Board health checks**: per-target scheduled power-and-expect-banner checks run as the `healthcheck` user.
  Boards that keep failing go into maintenance and return to service when a later check passes; failures appear
  in Admin → Overview. API under `/api/v1/targets/<id>/health-check`.
- **Usage reports** (admin): utilisation per target and tag, idle reservations, per-user hours and waitlist
  times as JSON or CSV; `targethub report`.
- **SSH, Telnet and debugger tunnels**: a new `tunnel` capability forwards a TCP service next to the agent
  (a board's SSH/Telnet server, or an OpenOCD/J-Link GDB server the agent starts for the session) to the
  user's computer with `targethub tunnel <session> [--local-port N | --stdio]`. The destination and helper
  command come only from the agent's local config; sessions are exclusive and close with the reservation.
- **Teams**: group users and reserve boards for a team (Admin → Teams, `/api/v1/teams`, `targethub teams`). Boards
  without a team stay open; restricted boards can be reserved or queued for only by members and admins. The
  usage report adds hours per team.
- **Searchable transcripts**: `GET /api/v1/transcripts/search` and `targethub grep` find sessions whose console
  output contains some text.
- **S3-compatible artifact storage** (`ARTIFACT_STORAGE=s3`, bucket, prefix, endpoint for MinIO): agents are
  redirected to short-lived bucket links; earlier local artifacts keep working. `boto3` is now installed in the image.
- **Provider plugins**: add a power controller, debugger or other server-side driver from a package entry point
  (`targethub.providers`) or `TARGETHUB_PROVIDER_PLUGINS`, selected with `"driver": "<name>"`. See
  docs/developer-guide/provider-plugins.md. `GET /api/v1/providers/plugins` lists what loaded.
- Web UI: upload or pick firmware in the deploy panel, **Admin → Health checks** and **Admin → Reports** (with CSV download).
- README rewrite and `scripts/setup.sh`, a one-command setup for Linux and macOS.
- Production clients: the Python CLI covers the complete user/operator workflow, and the VS Code extension
  adds waitlist, session, tunnel, deploy/artifact, transcript, team/report workflows with WebSocket
  terminals and server-side token revocation.
- Production Pi/Yocto deployment: persistent install controls for read-only roots, strict preflight,
  BusyBox-safe group membership, stable SSH/serial resources and hardened reboot persistence.

### Fixed
- The production Docker requirements now install `cryptography`, which is required by the Hub's
  browser-terminal AES-GCM service; this removes a worker-boot failure that is not visible in the
  development environment.
- Documentation now has a first-user lab walkthrough, current production evidence and a strict
  MkDocs CI build; malformed repository/download placeholders were corrected. Frontend lockfiles were
  updated to remove the reported React Router and `ws` advisories.
- Console transcripts could come back with chunks out of order when several were stored within the same second; chunks now carry microsecond timestamps.
- PostgreSQL rejected NUL bytes from real serial streams and could leave the request transaction in a
  pending-rollback state. Transcripts now keep a visible `\\x00` representation while the live binary
  response remains unchanged, and database failures are rolled back before the request continues.
- DD cycle/reset now stops if OFF is not confirmed; redirects are never followed with credentials, and
  API-key traffic over HTTP requires explicit closed-lab opt-in.
- TCP tunnels apply backpressure instead of dropping protocol bytes, serialize per-resource opens, and
  close Agent-side sockets/helpers promptly after client disconnect.

### Upgrade notes
- Migrations run automatically on startup. Back up before upgrading. The current head is
  `20261231_02`, including centralized Agent configuration, the per-session terminal generation
  used to reject stale SSH/Telnet reconnect and close operations, and removal of legacy
  demonstration capabilities.
- Deploy and migrate the Hub before upgrading Agents. Then replace/reinstall the Agent runtime on every
  rig that will use browser SSH/Telnet and verify it returns online. Existing Agents can retain serial,
  DD and raw tunnel workflows, but must run the matching latest runtime for browser terminals.
- Uploaded artifacts are stored in the `artifacts` volume, which `scripts/backup.sh` does not include.

## v0.2.0 — 2026-10-27

Server, agents and web UI ready for team deployment. DD power, Raspberry Pi/Windows agents and real
boards have been verified with simulators only; see docs/MANUAL_VERIFICATION_CHECKLIST.md.

### Upgrade notes
- The PostgreSQL volume changed from `targethub_postgres_data` to `<project>_pgdata`: copy it before the
  first start (docs/operations/upgrade.md). Redis and MinIO are no longer used.
- Everyone signs in again once (refresh-token sessions). CI should use personal API tokens.
- Simulated providers are disabled outside development; capabilities without a real backend are refused.
  Demo servers: `ALLOW_SIMULATED_PROVIDERS=true`.
- `/metrics` requires `METRICS_TOKEN` or an admin token. The legacy dashboard is removed.
- Upgrade agents to 0.2.0.

### Lab features
- Live availability for all users, tags, maintenance/retired status with a reason, lab calendar.
- Reservation policy (max duration, advance booking, per-user limit, warnings, retention), extend,
  reserve-any-by-tag, waitlist with automatic assignment, admin force release.
- In-app notifications and Slack / Teams / HMAC-signed generic webhooks (reservation, waitlist, target and
  agent events; `agent.offline` is sent once, `agent.online` on return).
- Background scheduler: expiry, ending-soon warnings, waitlist, agent liveness, retention, gauges.

### Sessions, serial and power
- WebSocket serial console (xterm.js) with buffered agent reads, reconnect and downloadable transcripts.
- Asynchronous operations (`wait=false`, 202 + polling) for long deploys.
- DD Endpoint Control API driver on the server, with confirmation polling and power-cycle reset; HTTP power controllers;
  secrets referenced by environment variable only.

### Accounts and security
- Roles admin / user / viewer; disable users; 15-minute access tokens with rotating refresh tokens and reuse
  detection; sign out everywhere; personal API tokens; PBKDF2 600k with transparent rehash.
- `python -m app.manage` / `scripts/reset_admin_user.sh` for console recovery.

### Agents
- Agent 0.2.0 for Linux, Raspberry Pi and Windows (pyserial, Scheduled Task installer with checksum
  verification and ACL-protected config); concurrent operations with per-resource locks; serial background
  reader, session takeover, idle reaper and path allowlist; DD fallback; built-in `sim://` board.

### Web UI
- Admin overview with a configuration check (offline/disabled agents, missing resources, unset secret
  variables, simulated capabilities) shown on the overview and on each affected target; `GET /api/v1/system/overview`.
- **Test connection** for DD and HTTP power capabilities (`POST /api/v1/system/power-check`, read-only).
- Admin sections have their own URLs (`/app/admin/<section>`); HTTP power basic auth; clearer error texts.
- Redesigned targets page, reservations, sessions and session workspace, calendar, account page,
  notification bell; admin targets (capability editor for agent/DD/HTTP backends), users, agents
  (Linux/Windows install commands), settings (policy, webhooks), overview and activity log.

### Operations
- `scripts/install.ps1` for Windows servers; `install.sh --image`; fixed an `install.sh` abort when `.env`
  lacked a key.
- CI: lint, backend on SQLite and PostgreSQL migrations, live agent E2E, frontend, Playwright, Windows agent
  tests, Docker build-and-boot. Release workflow publishes a multi-arch image (amd64/arm64) and release assets.
- Simulators: DD mock server, pty virtual board, demo lab and its verifier.
- Documentation rewritten: install, user, admin, agents, DD power, upgrade, troubleshooting, security, architecture.

### Clients
- Python SDK/CLI and VS Code extension cover the release workflow, personal tokens, waitlist, sessions,
  WebSocket console/tunnels, deploy/artifacts, transcript search, reports, teams and audit administration.

## Unreleased (pre-0.2.0)

### Security
- Login, password change and admin bootstrap are rate limited after repeated failures (`AUTH_MAX_FAILURES`, `AUTH_FAILURE_WINDOW_SECONDS`); responses are 429 with `Retry-After`.
- Agent enrollment tokens are claimed atomically, so concurrent requests cannot both mint a credential.

### Agent
- Installer works on BusyBox/Yocto images without `curl`, `useradd`, `getent` or `usermod` (falls back to
  `wget`, Python downloads, `adduser` and a validated direct group-membership update).
- Agent verifies its config is writable before spending a single-use enrollment token.
- TargetHub 0.2.0 was installed persistently on a Raspberry Pi 5 (Yocto 5.0.15, read-only NFS root):
  secure one-time enrollment, FTDI serial, SSH tunnel, 958-byte PostgreSQL transcript, independent port
  reopen, stable key-only SSH and two successful reboot recoveries. External DD, GPIO relay polarity and
  ARM64 J-Link tooling remain field-gated.

## v0.1.0 — 2026-10-22

First tagged release (local tag; not published).

### Security
- Hub refuses to start with an empty, placeholder or short `SECRET_KEY` outside development/test; compose files require it.
- Non-admin API responses no longer expose `provider_key`, `provider_config`, `agent_id` or `resource_id` (targets, capabilities, sessions, operation results).
- Reservation overlap check runs under a per-target lock (verified on SQLite and PostgreSQL 16).
- Agent installer verifies sha256 of installer and agent, requires `https://` unless `--allow-insecure-http`, runs the agent as a dedicated `targethub` user under a hardened systemd unit.

### Agent (Raspberry Pi / Linux, stdlib-only Python)
- GPIO power on/off/status/cycle/reset (sysfs and gpiod backends, active-low, pulse), checksummed deploy, USB/serial discovery, TLS CA bundle option, graceful SIGTERM, jittered backoff, sd_notify watchdog.
- Hub routes power and deploy sessions through agent operations (opt-in `transport=agent`) with per-family allowlists, timeouts and stale-operation reaping.

### Hub, UI and ops
- React UI: reservations, targets, session workspace with serial terminal, power and deploy panels, admin (agents/enrollment with checksum-verified install command, users, audit, targets).
- Request-id correlated logs, JSON log mode, audit action filter, `/metrics`, `/health/live`, `/health/ready`.
- `scripts/backup.sh` / `scripts/restore.sh` (checksummed), Caddy TLS compose overlay, loopback-only datastore ports.

### Clients
- Python SDK (`targethub_sdk`) and `targethub` CLI.
- VS Code extension: target tree, reserve/release, power commands, serial output channel.

### Testing
- Backend pytest suite, live hub + real agent E2E (`scripts/e2e-agent.sh`), Playwright browser smoke (`scripts/e2e-ui.sh`), frontend vitest, SDK/CLI tests, extension compile and vitest. CI workflow covers each.

### Known limitations
- Real DD behavior, GPIO relay wiring/polarity and firmware flashing are field-gated until the DD API
  specification/live service and lab relay/ARM64 J-Link package are supplied.
- A public-DNS HTTPS/Caddy certificate issuance and a Windows-agent-on-Windows run remain manual gates.
- Sessions still expose `agent_id`/`resource_id` to the session owner.
- No PostgreSQL exclusion constraint for reservations; locking relies on the tested application-level row lock.
