# TargetHub

> **One Platform. Every Target.**

TargetHub is an internal embedded-lab orchestration platform for sharing physical and IP-accessible targets. Each engineering team operates its own independent TargetHub instance, manages its own users and hardware, and reserves targets before opening serial, power, deployment, SSH/Telnet, or debugger sessions.

**Current version line:** `0.2.x` development baseline  
**Canonical branch:** `develop`  
**Current maturity:** internal production pilot with real serial/SSH hardware qualification
**License:** Apache-2.0

> The lab server and persistent Raspberry Pi 5 Agent have passed enrollment, real FTDI serial,
> PostgreSQL transcript, raw SSH tunnel, SSH-key persistence and reboot qualification. A live DD
> service has also been inventory-verified and controlled through a read-only field test. Browser
> SSH/Telnet is implemented and security-reviewed; its real-board qualification requires the Hub
> migration and matching Agent runtime.

## What TargetHub provides

| Area | Capability |
| --- | --- |
| Reservations | Reserve now/later, extend, release, calendar, per-target waitlist, policy limits and maintenance state |
| Targets | Responsive target tiles with status, vendor/model, lab/location, team restriction, capabilities and direct reservation actions |
| Sessions | Reservation-bound and capability-bound exclusive access |
| Serial | Browser WebSocket console, buffering, transcript download and transcript search |
| Power | DD Endpoint Control API; simulated mode is available only for demonstrations |
| Deployment | Arbitrary binary/image artifacts, SHA-256 verification, local or S3-compatible storage and project-specific Agent commands |
| Network/debug | Browser SSH/Telnet xterm sessions plus separate raw SSH, Telnet, HTTP and GDB CLI tunnels; optional OpenOCD/J-Link helper startup |
| Agents | Linux, Raspberry Pi and Windows agents with outbound-only communication |
| Administration | Admin/user/viewer roles, invite-only self-registration, teams, audit, health checks, notifications, reports and API tokens |
| Automation | REST API, Python SDK/CLI, VS Code extension and CI/HIL workflows |

The Python CLI and VS Code extension cover the production user workflow: reservations/waitlist,
sessions, serial consoles, tunnels, power, deploy/artifacts, transcript search, teams and reports.

## Deployment model

Each team runs a separate server instance:

```text
Team users and automation
          |
          v
TargetHub server (Windows or Linux)
  - React UI and FastAPI API
  - PostgreSQL
  - persistent artifacts
          |
          +--> optional agents near hardware
```

The current standard internal deployment is `http://<server-ip>:5051` on the trusted organizational LAN.
Port 5051 is the installer default; deployments may override it with `--port`/`-Port`. The API container
still listens internally on port 8000. Do not expose the published host port to the public
internet. HTTPS remains available as an optional reverse-proxy deployment for environments that have
certificates and DNS.

## One-command server installation

### Windows 10/11

```powershell
git clone https://github.com/omkar-motaghare/TargetHub.git
cd TargetHub
git checkout develop
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

The installer requests UAC elevation, installs Docker Desktop if needed, starts Docker, generates protected secrets, builds and starts the stack, creates a Private/Domain firewall rule, registers startup, and verifies liveness/readiness.

If Windows or WSL requests a reboot, reboot and run the same command again. Existing `.env`, database and artifact volumes are reused.

### Debian 12, Ubuntu 22.04/24.04 or Raspberry Pi OS Bookworm

```bash
git clone https://github.com/omkar-motaghare/TargetHub.git
cd TargetHub
git checkout develop
sudo ./scripts/install.sh
```

The installer installs Docker Engine/Compose and required host packages when absent, generates mode-`0600` secrets, enables Docker at boot, starts the stack and verifies liveness/readiness.

### Verify

```text
http://<server-ip>:5051/app
```

```bash
docker compose ps
curl http://<server-ip>:5051/health/live
curl http://<server-ip>:5051/health/ready
```

Use the bootstrap token printed by the installer to create the first administrator. Never share `.env` or enrollment tokens.
Afterwards, administrators can create users directly or issue expiring, one-time invitation links; there
is no open public signup.

## Agents and targets

An agent is optional for reservation-only targets or server-side DD power. Use an agent when TargetHub
must reach serial ports, project-specific transfer/update commands, debuggers or network services next
to the target.

1. Open **Admin → Agents**.
2. Create a one-time enrollment for Linux/Raspberry Pi or Windows.
3. Run the generated command on the agent host.
4. Wait for the heartbeat and resource inventory.
5. Create a target and link capabilities to reported resources.

The Windows enrollment installer now installs Python 3.12 and `pyserial` automatically if Python 3.10+ is missing. Linux agents run as hardened `systemd` services; Windows agents run as SYSTEM scheduled tasks at startup.

## Day-2 operations

| Task | Command or guide |
| --- | --- |
| Status | `docker compose ps` |
| Logs | `docker compose logs -f api` |
| Restart | `docker compose restart` |
| Re-run/repair install | Windows: `scripts\install.ps1`; Linux: `scripts/install.sh` |
| Public HTTPS | `scripts/install.sh --domain hub.example.com` or the equivalent PowerShell option |
| Backup | `scripts/backup.sh backups/` |
| Restore | `scripts/restore.sh --yes <backup>` |
| Upgrade | Back up, pull `develop` or an approved release, rerun the installer |
| Admin recovery | `scripts/reset_admin_user.sh` |
| Qualification | `docs/MANUAL_VERIFICATION_CHECKLIST.md` |

Keep `.env` stable and backed up. `-Force`/`--force` rotates secrets and should be used only intentionally.
For browser SSH/Telnet releases, apply the Hub migration before replacing the Agent runtime on the
selected rig. The Agent creates the SSH/Telnet connection inside that rig's network; the Hub never
dials the private board directly.

## Current limitations and release blockers

- Real-hardware field qualification is incomplete for browser SSH/Telnet and several debugger workflows.
- Live DD inventory and confirmation behavior have been verified, but destructive power-cycle and reset
  qualification must be completed against an approved board.
- Serial unplug/replug, ARM64 J-Link flashing/debug, board web/Telnet validation and the current NTP outage
  remain open hardware gates.
- Browser FTP, SFTP, SCP and file transfer are deliberately not provided. Raw CLI tunnels remain
  available for independently managed client tools.
- Native vendor USB protocols require a future USB/IP path when the device cannot operate as serial, CAN,
  Modbus or a debugger over a fixed TCP service.
- Windows server startup currently depends on Docker Desktop and a registered logon-triggered task; pre-logon Windows Server behavior still needs qualification.
- Published-image installation and signed internal distribution are not yet the default; source builds are currently supported.
- Automated backup scheduling, rollback orchestration and a `targethub doctor` command are planned production-hardening work.
- SSO, timed session replay and per-team policy limits remain planned.

See the [current project status](docs/project-status.md), [roadmap](docs/development/ROADMAP.md) and [manual verification checklist](docs/MANUAL_VERIFICATION_CHECKLIST.md).

## Documentation

- [Installation](docs/getting-started/install.md)
- [First-time lab test walkthrough](docs/getting-started/first-lab-test.md)
- [User guide](docs/user-guide/using-targethub.md)
- [Administration](docs/admin-guide/administration.md)
- [Team adoption and access-control playbook](docs/targethub-team-adoption-playbook.md)
- [Project continuation handoff (2026-12-28)](docs/project-continuation-2026-12-28.md)
- [Agent guide](docs/agents/agent-guide.md)
- [Raspberry Pi](docs/agents/raspberry-pi.md)
- [Architecture](docs/architecture/overview.md)
- [Backup and restore](docs/deployment/backup.md)
- [Upgrade and rollback](docs/operations/upgrade.md)
- [Security](docs/operations/security.md)
- [Current project status](docs/project-status.md)

## Repository layout

```text
backend/            FastAPI application, migrations, tests and agent installers
frontend/           React/TypeScript user interface
sdk/python/         Python SDK and targethub CLI
vscode-extension/   VS Code extension
docs/               Product, user, admin, operations and architecture documentation
scripts/            Server install, backup/restore, recovery and end-to-end scripts
tools/              Simulators and demo-lab utilities
```

Development work is currently performed on `develop`.