# Administration

Everything here is under **Admin** in the web UI and needs the *admin* role. All changes are recorded in
the **Activity log** (audit), filterable by user, action and target.

## Overview

**Admin → Overview** shows live counts (targets, reservations, sessions, waitlist, agents) and a
**configuration check** that lists what will stop users from working, e.g. a capability whose agent is offline
or disabled, a missing agent resource, a power capability without a driver, a simulated capability on a
production server, or a secret environment variable (`api_key_env`, `bearer_token_env`, …) that is not set
on the server. The same problems appear on each affected target in **Admin → Targets**. Start here after
installing, upgrading or changing `.env`.

It also surfaces operations counters so you can triage quickly: reservations ending soon (using the
configured warning window), age of the oldest waiting waitlist entry, enabled/failing health checks,
targets quarantined by health checks, and active/ready browser file transfers.

```bash
targethub overview         # JSON snapshot for dashboards/automation
targethub overview --csv   # one-row CSV snapshot
targethub issues --severity error --limit 20
```

API endpoints:

- `GET /api/v1/system/overview`
- `GET /api/v1/system/overview.csv`
- `GET /api/v1/system/issues?severity=all|error|warning&offset=0&limit=100`

`overview` accepts `severity` and `issues_limit` filters for the embedded issue list. Use
`/system/issues` when you need paginated issue feeds for external dashboards or ops bots.

## Users and roles

**Admin → Users** supports both direct account creation (username, display name, e-mail, role and a
temporary password) and invite-only self-registration. Direct creation remains available for break-glass
or tightly managed onboarding.

For an invitation, enter the recipient's e-mail, optional display name, role and lifetime. TargetHub
shows a one-time registration URL. Copy and share that URL only with the intended recipient; the raw
invitation token is never listed again. The recipient chooses a username and password, while the e-mail,
display name and role remain fixed by the invitation. Invitations are listed with active, accepted,
revoked or expired status and active invitations can be revoked.

TargetHub **does not send invitation e-mail**. The e-mail is stored as an account/invitation identifier
and for future integrations. After creating an invitation, copy the URL and send it through your approved
team channel. Copy also works on plain internal HTTP through a browser fallback.

The Users and Invitations tables refresh every 15 seconds and immediately when the browser tab regains
focus, in addition to the manual **Refresh** buttons.

| Role | Typical use |
| --- | --- |
| admin | Lab owners. Manage everything, force-release reservations. Keep this group small. |
| user | Engineers who reserve and use boards. |
| viewer | Managers, other teams, dashboards: read-only availability and calendar. |

- **Disable** a user instead of deleting them when someone leaves. They are signed out immediately
  (access and refresh tokens and API tokens stop working) and their history stays intact.
- **Reset password** sets a new temporary password and signs the user out everywhere.
- Passwords must be at least 8 characters and include an uppercase letter, a number and a special
  character. Quotes and other punctuation are accepted.
- Login, password change and bootstrap are rate limited per IP (`AUTH_MAX_FAILURES`,
  `AUTH_FAILURE_WINDOW_SECONDS`). Invitation registration attempts are also rate limited
  (`REGISTRATION_MAX_ATTEMPTS`, `REGISTRATION_WINDOW_SECONDS`).

There is intentionally no open public signup endpoint. Invitation creation, listing and revocation are
admin-only; accepting a valid invitation is the only public account-creation path. Invitation creation,
revocation and acceptance are recorded in the activity log.

### Recovering access

If no admin can sign in, use the server console (no web access needed):

```bash
scripts/reset_admin_user.sh                 # list users
scripts/reset_admin_user.sh reset alice     # prints a new random password for alice
scripts/reset_admin_user.sh create rescue   # new admin with a random password
scripts/reset_admin_user.sh enable alice    # re-enable a disabled account
```

On Windows or without the script: `docker compose exec api python -m app.manage --help`
(`list-users`, `reset-password`, `create-admin`, `enable-user`, `make-admin`; add `--password-stdin`
to set a password you choose). These actions are audited as `manage.*`.

## Targets

**Admin → Targets** manages the inventory.

- **Name**, **lab**, description and physical inventory fields.
- **Status**: *available*, *maintenance* (with a reason shown to users, no new reservations) or *retired*.
  Changing the status notifies webhooks (`target.status`).
- **Force release** ends someone's reservation (they are notified, the waitlist advances). Use it for
  abandoned boards.

### Capabilities

A target has one or more capabilities. Each is backed by one of these:

| Backend | Where it runs | Use for |
| --- | --- | --- |
| **Agent hardware** | On an agent host | Serial consoles, deploy/update commands, SSH/Telnet/HTTP/GDB tunnels and reservation-bound FTP/SFTP files. Pick a reported matching resource. |
| **DD power system (server)** | On the TargetHub server | DD relay endpoints. No agent needed. See [DD power](../power/dd-power.md). |
| **HTTP bridge (server, JSON config)** | On the TargetHub server | Deploy, debugger and network bridges that implement TargetHub's REST contract. |
| **Simulated (demo only)** | Server | Demos and training. Refused unless `ALLOW_SIMULATED_PROVIDERS=true`. |

Agent-backed capabilities only reference a resource. The actual device path, destination or update
command lives in the agent's local configuration, so a compromised server cannot make an agent open
arbitrary devices or run arbitrary commands.

Only the **SSH / Telnet / HTTP / GDB tunnel** capability provides end-to-end TCP forwarding. It can
carry one fixed TCP service configured on the Agent; the Hub never chooses the destination host or port.
Raw forwarding remains separate from browser SSH/Telnet. Map browser SSH and Telnet capabilities to a
`tunnel` resource with matching protocol. SSH additionally requires a valid `SHA256:<base64>` pin.
Never clear a mismatch to restore access; rotate the pin only after verifying the key out of band.
Deploy the Hub migration and matching Agent runtime before enabling a browser terminal on that Agent.

FTP/SFTP capabilities are Agent-backed only. A file resource's `root`, FTP passive range or SFTP host-key
pin remains local to the Agent. The Hub never accepts credentials in managed resource metadata.

| File-transfer setting (`.env`) | Default | Meaning |
| --- | --- | --- |
| `FILE_TRANSFER_DIR` | `file_transfers` | Private shared spool; Docker mounts `file_transfers:/data/file-transfers`. |
| `FILE_TRANSFER_SHARED` | `false` | Set `true` for the deployed shared-volume topology. |
| `FILE_TRANSFER_GLOBAL_MAX_BYTES` / `ACTIVE` | 20 GiB / 100 | Global admitted spool bytes and active transfers. |
| `FILE_TRANSFER_USER_MAX_BYTES` / `ACTIVE` | 2 GiB / 4 | Per-user limits. |
| `FILE_TRANSFER_AGENT_MAX_BYTES` / `ACTIVE` | 4 GiB / 8 | Per-Agent limits. |
| `FILE_TRANSFER_MAX_FILE_BYTES` | 512 MiB | Per-file limit. |
| `FILE_TRANSFER_TTL_SECONDS` | 3600 | Upper lifetime for ready and incomplete spool state. |

Every Hub worker must see the same `FILE_TRANSFER_DIR`. Local disk is supported only for a single worker;
multi-worker deployments must use a persistent shared mount. Reject a deployment if different workers
cannot read the same transfer directory.

## Agents

**Admin → Agents** shows each agent's status (online when it sent a heartbeat in the last 45 s), host,
platform, agent version and discovered resources.

- **Create enrollment** issues a single-use token valid for 30 minutes and shows install commands for
  **Linux / Raspberry Pi** and **Windows**. Run the command on the host. Details: [agent guide](../agents/agent-guide.md).
- **Disable** stops an agent from receiving work; **Revoke credential** forces re-enrollment (use it if a
  host is lost or compromised). A disabled or revoked agent name can be re-enrolled.
- Offline and back-online transitions are announced to webhooks (`agent.offline`, `agent.online`).
- **Managed configuration** is an expandable structured editor per Agent. Choose a direct TCP, SSH or Telnet tunnel
  or a deploy/tunnel profile already reported by that Agent, then save a new immutable version. There is
  no JSON, command or secret input. SSH requires a host-key fingerprint; local profiles supply protocol
  and pin policy on the Agent. Serial and power are intentionally unavailable.
- For a browser terminal, map the published SSH/Telnet resource to a target capability and use the
  session page to connect. The old raw `tunnel` capability remains a separate CLI/GDB workflow.
- Desired/apply versions and `pending`, `applied`, `failed` or `rolled_back` status are shown with
  timestamp and sanitized message. If another admin publishes first, the editor reloads the current
  expected version and keeps the draft for review.
- A failed or rolled-back revision stays in history. Correct the local allowlist or publish a corrected
  newer revision; do not modify/delete history. Publish an empty resource list to return to local-only
  resources without deleting the audit trail.

## Teams

**Admin → Teams** groups users and can reserve boards for a team. A board that belongs to no team is open to
everyone, as before. Once a board is assigned to one or more teams, only members of at least one of those
teams can reserve it or join its waitlist; everyone else sees the board (with its teams) and
gets a clear message. Admins can always reserve any board. Deleting a team opens its boards again.
Existing reservations are never cancelled when membership changes. **Reports** include hours per team
(a user in several teams counts in each). API: `/api/v1/teams`; CLI: `targethub teams`.

## Board health checks

A health check powers a board and waits for text on its serial console (a boot banner or login prompt). It
catches boards that have silently stopped booting before an engineer does. Configure it per target with
**Admin → Health checks** (choose a target, then *Set up* or *Edit*), or with `PUT /api/v1/targets/<id>/health-check` (admin only):

```json
{"enabled": true, "boot_pattern": "login:", "interval_minutes": 1440, "boot_timeout_seconds": 60,
 "power_operation": "cycle", "failure_threshold": 2, "auto_maintenance": true}
```

The target needs one enabled **serial** and one enabled **power** capability. How a check runs:

1. TargetHub books the board for the check as the user `healthcheck`. If somebody has it reserved, the check is
   **skipped** (not a failure) and retried within 15 minutes.
2. It opens the console, discards old output, applies `power_operation` (`cycle`, `reset` or `on`) and reads
   until `boot_pattern` appears or `boot_timeout_seconds` pass.
3. It always releases the board afterwards. The result is stored (the last 100 are kept) and shown with
   `GET .../health-check/results`.
4. After `failure_threshold` failures in a row the board goes into **maintenance** with the reason "Health
   check failed: ...", users are told through the usual `target.status` notification and webhook, and the
   failure appears under **Admin → Overview**. Set `auto_maintenance` to `false` to only report.
5. A board quarantined by its own check is checked again on schedule and **returns to service** when a check
   passes. Boards an admin put in maintenance by hand are left alone.

`POST .../health-check/run` runs a check immediately. The operations of each check appear in the activity log as the user `healthcheck`, and
`targethub_health_checks_total{status}` is exported on `/metrics`. A check that cycles power is disruptive,
so choose the interval and quiet hours accordingly.

## Usage reports

**Admin → Reports** shows how the lab is used, to decide what to buy, retire or fix:

- **Utilisation** per target and per tag: booked hours and the percentage of the period each board was held.
  Reservations count for the time they actually held the board (until release or expiry; a running one counts
  until now) and are clipped to the period.
- **Idle reservations**: reservations that held a board without anyone opening a session on it, with the hours
  held, per target, per user and as a share of all booked time.
- **Per-user** booked and idle hours.
- **Waitlist**: how many entries were fulfilled, expired or cancelled, and the average and longest wait.
  The summary also exposes median and p95 wait, plus a status-count map for dashboards.

Automated health checks (`healthcheck` user) are not counted as usage.

```bash
targethub report --days 30                  # JSON summary
targethub report --days 30 --csv targets    # also: users, teams, idle, waitlist
```

The API is `GET /api/v1/reports/usage?from=<iso>&to=<iso>` (default: the last 30 days, at most 366 days) and
`GET /api/v1/reports/usage.csv?kind=targets|users|teams|idle|waitlist`. CSV cells that start with `=`, `+`, `-` or
`@` are prefixed with `'` so that spreadsheets do not run user-supplied text as formulas.

## Firmware artifacts

Users with the *user* or *admin* role can upload firmware images from the **Deploy firmware** panel of a deploy
session (*Upload a file*, or pick one uploaded earlier), with `POST /api/v1/artifacts`, or with
`targethub artifact upload`. TargetHub stores each file on the server's disk, records its SHA-256, and
deploys it by id: the agent receives a signed link that expires after 15 minutes and verifies the checksum
before flashing. Only the uploader or an admin can delete an artifact.

| Setting (`.env`) | Default | Meaning |
| --- | --- | --- |
| `ARTIFACT_DIR` | `artifacts` (`/data/artifacts` in Docker) | Where uploaded files are stored. The Docker stack mounts a named volume `artifacts` here. |
| `ARTIFACT_MAX_BYTES` | 536870912 (512 MiB) | Largest accepted upload. |
| `ARTIFACT_URL_TTL_SECONDS` | 900 | Lifetime of the signed download link given to an agent. |

### Storing artifacts in S3 or MinIO

Set `ARTIFACT_STORAGE=s3` to keep new uploads in an S3-compatible bucket instead of on the server's disk,
so the images survive a rebuilt server and are included in your bucket's own backups.

| Setting (`.env`) | Meaning |
| --- | --- |
| `ARTIFACT_STORAGE` | `local` (default) or `s3` |
| `ARTIFACT_S3_BUCKET` | bucket name (required with `s3`) |
| `ARTIFACT_S3_PREFIX` | key prefix, default `artifacts/` |
| `ARTIFACT_S3_ENDPOINT_URL` | only for non-AWS stores such as MinIO or Ceph, for example `https://minio.lab:9000` |
| `ARTIFACT_S3_REGION` | region, if your store needs one |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | credentials (an instance role works too on AWS) |

The server streams each upload to a temporary file to compute the SHA-256, copies it to the bucket and removes
the temporary file. Agents still ask TargetHub for the signed link (so the same expiry and checks apply); TargetHub
answers with a redirect to a five-minute link on the bucket, so firmware bytes do not pass through the server. The
credentials need `s3:PutObject`, `s3:GetObject`, `s3:DeleteObject` on the prefix. Each artifact remembers where it
was stored, so switching the setting later does not break earlier uploads. The bucket stays private; agents never
need bucket credentials.

`TARGETHUB_PUBLIC_URL` must be an address the **agents** can reach, because the signed link is built from it;
agents also require HTTPS unless configured with `allow_insecure_http`. `scripts/backup.sh` backs up the
database only: the artifact files are in the `artifacts` volume, so back that up separately if you need the
uploaded images. A database restored without the volume keeps the artifact records, but deploying one reports
that its file is missing and it must be uploaded again.

## Reservation policy

**Admin → Settings → Reservation policy** (users can read it; only admins change it):

| Setting | Default | Meaning |
| --- | --- | --- |
| Max duration | 480 min | Longest single reservation, including extensions |
| Default duration | 60 min | Preselected in the reserve dialog |
| Max advance booking | 30 days | How far ahead a reservation may start |
| Max active reservations per user | 0 (no limit) | Concurrent reservations one user may hold |
| Max active sessions per reservation | 0 (no limit) | How many sessions one reservation may keep open at once |
| Expiry warning | 10 min | "Ending soon" notification before the end (0 = off) |
| Allow extend when waitlisted | off | If off, nobody can extend while others are waiting |
| Target cooldown | 0 min | Minimum idle gap between consecutive reservations on the same board |
| Blocked weekdays | none | Weekdays where non-admin users cannot start reservations (0=Mon .. 6=Sun) |
| Overview waitlist stale threshold | 120 min | Add a warning issue when oldest waiting entry crosses this age |
| Overview ending-soon alert count | 5 | Add a warning issue when this many reservations are ending soon |
| Waitlist entry lifetime | 24 h | Unfulfilled entries expire |
| Transcript retention | 30 days | Serial transcripts are deleted afterwards |
| Audit retention | 365 days | Audit entries are deleted afterwards |

Admins are exempt from the duration, advance-booking and per-user limits, and can extend while others wait.

## Notifications and webhooks

**Admin → Settings → Webhooks** sends events to chat or automation. Formats:

- **Slack**: incoming-webhook URL.
- **Microsoft Teams**: incoming-webhook / workflow URL (MessageCard).
- **Generic**: JSON `{"event", "message", "data", "timestamp", "instance"}`. With a secret, each request carries
  `X-TargetHub-Signature: sha256=<HMAC-SHA256 of the body>` and `X-TargetHub-Event`.

Events: `reservation.created`, `reservation.released`, `reservation.expiring`, `reservation.expired`,
`reservation.extended`, `waitlist.fulfilled`, `target.status`, `agent.offline`, `agent.online`.
**Send test** posts a sample event. Deliveries are retried 3 times and never block users. Secrets are
write-only in the UI.

## Monitoring

- `GET /health/live` (process up) and `GET /health/ready` (database reachable) for load balancers.
- `GET /metrics` (Prometheus) needs `Authorization: Bearer $METRICS_TOKEN` (from `.env`) or an admin token.
  It includes request counts/latency, provider operation counts and gauges for active reservations,
  sessions, online agents and waitlist length.
- Logs: `docker compose logs api`; set `TARGETHUB_LOG_FORMAT=json` for log shippers. Every response carries
  an `X-Request-ID` that also appears in the log lines.

## Backups

See [Backup and restore](../deployment/backup.md). Back up before every upgrade.
