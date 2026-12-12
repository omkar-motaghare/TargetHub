# Current project status

**Baseline:** `develop`  
**Version line:** `0.2.x`, preparing the next release candidate  
**Intended distribution:** internal organizational use; one independently managed TargetHub instance per team

## Status summary

| Area | Status | Notes |
| --- | --- | --- |
| Core API/domain | Implemented | Users/RBAC, targets, capabilities, reservations, sessions, agents, waitlist, teams, artifacts, audit, reports and health checks |
| React UI | Implemented | Includes responsive target tiles, reservation actions, administration, reports and health-check views |
| PostgreSQL/Alembic | Implemented | Fresh installs and the 0.1 → 0.2 staged upgrade verified; invite-registration head is `20261130_01` |
| Windows server installer | Pilot-ready | Installs Docker Desktop, starts stack, repairs configuration, creates firewall/startup task and performs health checks |
| Linux server installer | Pilot-ready | Installs Docker Engine/Compose on supported APT distributions and enables reboot persistence |
| Linux/Raspberry Pi agent | Implemented and partially field-verified | Persistent Pi 5 Yocto service passed two reboot tests, real FTDI serial and SSH tunnel |
| Windows agent | Implemented, field validation pending | Installer now bootstraps Python 3.12 and pyserial; real COM-port and reboot validation pending |
| Serial | Implemented and field-verified in core flow | Real Pi FTDI serial open/read/write/close and 958-byte PostgreSQL transcript verified; special keys/reconnect/unplug remain manual |
| Power | Implemented, hardware qualification pending | DD, HTTP and GPIO provider paths |
| Firmware deployment | Implemented, hardware qualification pending | Artifact upload/URL, checksum enforcement and configurable agent commands |
| SSH/Telnet/GDB tunnels | Implemented and SSH field-verified | CLI → WebSocket → Agent → Pi SSH completed; Telnet/GDB helper binaries and target wiring remain manual |
| CI/release | Present | CI/release workflows are implemented and quality-gated; public GitHub workflow evidence still needs a clean run after the next push |
| Operations | Implemented, field hardening ongoing | Backup, restore, blue/green upgrade and restart persistence verified; public HTTPS and scheduled backup policy remain deployment-specific |

## Confirmed manual evidence

- Windows server installation built the React frontend and Python backend image.
- PostgreSQL 15 initialized and all Alembic migrations completed.
- API and database containers became healthy.
- Server liveness/readiness checks succeeded after installer corrections.
- Raspberry Pi 4 Model B Rev 1.2 with Debian 12, ARM64, Python 3.11, synchronized clock, outbound network, GPIO tools and required groups is suitable as an agent host.
- Raspberry Pi 5 Model B on Yocto 5.0.15 is persistently enrolled at `raspberrypi5-production`; real
  FTDI serial and SSH tunnel traffic passed through TargetHub.
- The Pi Agent recovered after two reboots with the same config credential and stable SSH host key.
- A 0.1.0 production-style PostgreSQL backup was restored and migrated to 0.2.0 while preserving all users.
- Current local validation: 334 backend tests, 53 frontend tests, 29 SDK tests, 18 extension tests and live
  Agent E2E passed before the newest documentation-only audit.

## Current field-validation plan

1. Repair Pi NTP/DNS and repeat HTTPS enrollment.
2. Enroll a Windows agent and verify Python bootstrap, SYSTEM scheduled task and COM-port discovery.
3. Use RP2040-Zero for USB discovery and USB-CDC serial logs.
4. Use BeagleBone Black as an IP-only target for reservation and SSH/SFTP tunnel tests.
5. Use STM32F407 with ST-Link for flashing and OpenOCD GDB tunnel tests.
6. Evaluate J-Link after confirming the exact probe and target wiring.
7. Validate public DNS/TLS, Windows Agent, DD, relay polarity, ARM64 J-Link flashing and network isolation.

## Production blockers

- Complete real-hardware qualification and record evidence.
- Run clean CI at the release-candidate commit.
- Verify Windows and Linux reboot/startup behavior.
- Verify upgrade from a representative previous database and an actual restore.
- Confirm clean GitHub Actions release evidence and public TLS issuance.
- Produce approved internal images/packages so teams do not need a source build.
- Add scheduled backup retention and support diagnostics.

## Working conventions

- `develop` is the canonical working branch.
- Installer reruns reuse `.env` and persistent volumes.
- Do not use installer force options unless rotating secrets deliberately.
- Enrollment tokens are single-use, short-lived secrets and must not be shared in tickets or chat.
- Plain HTTP deployment is for trusted internal LAN/VPN use only and must not be exposed publicly.