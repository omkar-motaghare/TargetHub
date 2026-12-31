# Roadmap

## Product direction

TargetHub is an internal product. Each engineering team installs, operates and maintains its own independent instance on Windows or Linux. Installation, upgrade, backup, diagnostics and hardware onboarding must not require detailed Docker, Python, Node.js or PostgreSQL knowledge.

## Implemented on `develop`

- Reservations, future booking, policy limits, extension, calendar and per-target waitlist.
- Local accounts with admin/user/viewer roles, refresh tokens and personal API tokens.
- Responsive React UI, including detailed target tiles and direct reservation actions.
- Browser serial console, buffering, downloadable transcripts and transcript search.
- DD power provider; Agent GPIO and generic HTTP power are intentionally out of scope.
- Agent-backed serial, deployment and tunnel operations.
- Linux/Raspberry Pi and Windows agent installers.
- Firmware upload, local/S3-compatible storage and checksum-enforced deployment.
- SSH, Telnet and OpenOCD/J-Link GDB tunnels.
- Teams and team-restricted targets.
- Board health checks, reports, audit, notifications and provider plugins.
- One-command Windows server bootstrap, including Docker Desktop installation.
- One-command Debian/Ubuntu/Raspberry Pi OS server bootstrap, including Docker Engine installation.
- CI workflows and multi-architecture release workflow.

## Verified manually

- Windows server source build and startup.
- PostgreSQL initialization and complete Alembic migration chain.
- Healthy API and database containers.
- Installer liveness/readiness checks.
- Raspberry Pi 4 Debian 12 host prerequisites and serial/USB environment.

## Release-candidate priorities

1. Enroll a real Raspberry Pi agent and verify online/offline/restart behavior.
2. Validate RP2040-Zero USB-CDC serial console and transcript flow.
3. Validate BeagleBone Black reservation, SSH/SFTP and browser HTTP tunnel flow.
4. Validate STM32F407 deployment and OpenOCD GDB tunnel using ST-Link.
5. Validate Windows agent Python bootstrap, SYSTEM startup and COM-port access.
6. Verify the real DD power path.
7. Run clean backend, frontend, Docker, Windows and Playwright CI at the candidate commit.
8. Verify backup, full restore, upgrade and rollback with representative data.
9. Verify Windows and Linux reboot recovery.
10. Fix remaining runtime warnings and produce approved internal release images.

## Production-hardening backlog

- Scheduled backups with retention and restore verification.
- `targethub doctor` and redacted diagnostic bundles.
- Internal signed image/package distribution.
- Explicit support matrix and lifecycle policy.
- Upgrade/rollback orchestration.
- Disk, log, file-transfer and transcript retention safeguards.
- Gateway Agent profile for fail-closed network isolation: session-scoped SSH/Telnet/SFTP,
  controlled FTP passive-port proxying, local IP/port allowlists, firewall admission and cleanup.
- USB/IP profile for native vendor USB devices when a software package cannot use serial or GDB.
- Pre-logon unattended Windows runtime qualification.
- Optional SSO through Microsoft Entra ID/OIDC and LDAP.
- Timed serial-session replay.
- Per-team reservation-policy limits and richer team analytics.

See [Current project status](../project-status.md) and the [manual verification checklist](../MANUAL_VERIFICATION_CHECKLIST.md).