# Current project status

**Baseline:** `develop`  
**Version line:** `0.2.x`, preparing the next release candidate  
**Intended distribution:** internal organizational use; one independently managed TargetHub instance per team

## Status summary

| Area | Status | Notes |
| --- | --- | --- |
| Core API/domain | Implemented | Users/RBAC, targets, capabilities, reservations, sessions, agents, waitlist, teams, artifacts, audit, reports and health checks |
| React UI | Implemented | Includes responsive target tiles, reservation actions, administration, reports and health-check views |
| PostgreSQL/Alembic | Implemented | Fresh Windows Docker deployment and migrations verified manually |
| Windows server installer | Pilot-ready | Installs Docker Desktop, starts stack, repairs configuration, creates firewall/startup task and performs health checks |
| Linux server installer | Pilot-ready | Installs Docker Engine/Compose on supported APT distributions and enables reboot persistence |
| Linux/Raspberry Pi agent | Implemented, field validation pending | Raspberry Pi 4 Debian 12 baseline passed; board/relay/serial vertical slice pending |
| Windows agent | Implemented, field validation pending | Installer now bootstraps Python 3.12 and pyserial; real COM-port and reboot validation pending |
| Serial | Implemented, real-board validation pending | Browser console, buffering, transcripts and search |
| Power | Implemented, hardware qualification pending | DD, HTTP and GPIO provider paths |
| Firmware deployment | Implemented, hardware qualification pending | Artifact upload/URL, checksum enforcement and configurable agent commands |
| SSH/Telnet/GDB tunnels | Implemented, unreleased/field validation pending | Intended for IP-only targets, OpenOCD and J-Link server forwarding |
| CI/release | Present | CI and release workflows exist; current head still requires a clean release-candidate run |
| Operations | Partial | Manual backup/restore exists; scheduled backups, doctor, polished rollback and internal release packaging pending |

## Confirmed manual evidence

- Windows server installation built the React frontend and Python backend image.
- PostgreSQL 15 initialized and all Alembic migrations completed.
- API and database containers became healthy.
- Server liveness/readiness checks succeeded after installer corrections.
- Raspberry Pi 4 Model B Rev 1.2 with Debian 12, ARM64, Python 3.11, synchronized clock, outbound network, GPIO tools and required groups is suitable as an agent host.

## Current field-validation plan

1. Enroll the Raspberry Pi agent and verify heartbeat/offline recovery.
2. Enroll a Windows agent and verify Python bootstrap, SYSTEM scheduled task and COM-port discovery.
3. Use RP2040-Zero for USB discovery and USB-CDC serial logs.
4. Use BeagleBone Black as an IP-only target for reservation and SSH/SFTP tunnel tests.
5. Use STM32F407 with ST-Link for flashing and OpenOCD GDB tunnel tests.
6. Evaluate J-Link after confirming the exact probe and target wiring.
7. Validate backup/restore, host reboot recovery, upgrade and rollback.

## Production blockers

- Complete real-hardware qualification and record evidence.
- Run clean CI at the release-candidate commit.
- Verify Windows and Linux reboot/startup behavior.
- Verify upgrade from a representative previous database and an actual restore.
- Resolve remaining runtime warnings, including Gunicorn writable runtime/control path.
- Produce approved internal images/packages so teams do not need a source build.
- Add scheduled backup retention and support diagnostics.

## Working conventions

- `develop` is the canonical working branch.
- Installer reruns reuse `.env` and persistent volumes.
- Do not use installer force options unless rotating secrets deliberately.
- Enrollment tokens are single-use, short-lived secrets and must not be shared in tickets or chat.
- Plain HTTP deployment is for trusted internal LAN/VPN use only and must not be exposed publicly.