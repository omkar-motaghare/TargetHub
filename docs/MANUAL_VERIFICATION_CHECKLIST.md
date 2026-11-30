# TargetHub manual verification checklist

Use this checklist for the current `develop` release candidate. Record hardware, OS, commit SHA, configuration, expected result, actual result and evidence for each run. Never paste passwords, `.env`, agent credentials or enrollment tokens into findings.

## A. Server installation and lifecycle

- [x] Windows installer builds the current source, initializes PostgreSQL, runs migrations and reaches healthy state.
- [x] Windows local liveness/readiness checks succeed after installer fixes.
- [ ] Clean Windows 10/11 installation with Docker absent succeeds from one command.
- [ ] Windows restart and user logon restore Docker Desktop and TargetHub automatically.
- [ ] Clean Debian 12 installation succeeds from `sudo ./scripts/install.sh` with Docker absent.
- [ ] Clean Ubuntu 22.04 and 24.04 installations succeed.
- [ ] Linux reboot restores Docker and TargetHub automatically.
- [ ] Fresh first-admin bootstrap works and the token cannot create another first user.
- [ ] Other machines on the trusted LAN can open `http://<server-ip>:8000/app`.
- [ ] `.env` ACL/mode prevents ordinary users from reading secrets.

## B. Windows agent

- [ ] Create a fresh Windows enrollment.
- [ ] Run command from elevated PowerShell with Python absent.
- [ ] Installer installs Python 3.12 and pyserial automatically.
- [ ] Agent Scheduled Task runs as SYSTEM and reports online within about 15 seconds.
- [ ] Reboot without manual agent startup; heartbeat resumes.
- [ ] Connect USB serial adapter; COM resource appears.
- [ ] Browser serial console input/output and configured baud rate work.
- [ ] Config under `C:\ProgramData\TargetHub\agent` is unreadable to ordinary users.

## C. Raspberry Pi agent

- [x] Raspberry Pi 4 Debian 12/ARM64 host prerequisites inventoried successfully.
- [ ] Linux enrollment installs hardened systemd service.
- [ ] Agent reports online within about 15 seconds.
- [ ] Stop service; server marks offline within about 45 seconds.
- [ ] Reboot Pi; agent returns online automatically.
- [ ] Stable `/dev/serial/by-id` resource is reported.
- [ ] Browser console supports typing, buffering, reconnect and transcript download.
- [ ] Session/reservation end releases the serial port.
- [ ] Relay power operation is verified with correct polarity.
- [ ] Real flashing command succeeds and wrong checksum is rejected before flashing.

## D. RP2040-Zero target

- [ ] BOOTSEL connection appears as an RP2 USB mass-storage device.
- [ ] Known USB-CDC test firmware is loaded.
- [ ] Stable serial path appears and is mapped to a target.
- [ ] Boot banner/counter is visible through TargetHub.
- [ ] Unplug/replug and reopen behavior is clear and recoverable.

## E. BeagleBone Black / IP-only target

- [ ] Existing BBB data and OS are inventoried before modification.
- [ ] BBB receives an IP and SSH is reachable from the gateway agent.
- [ ] Reservation-only target can be booked without an agent capability.
- [ ] Session-bound SSH tunnel works for the reservation owner.
- [ ] SFTP/SCP works through the same SSH tunnel.
- [ ] Non-owner cannot open the tunnel.
- [ ] Releasing/expiring reservation closes the tunnel.
- [ ] Direct-IP bypass limitations are documented; network isolation is used for true enforcement.

## F. STM32F407 / debugger

- [ ] Exact board and probe wiring are documented.
- [ ] `st-info --probe` or OpenOCD detects the STM32F407.
- [ ] TargetHub deploy flashes a verified artifact using ST-Link.
- [ ] OpenOCD GDB tunnel starts and stops with the session.
- [ ] VS Code/GDB connects through the forwarded port.
- [ ] J-Link is evaluated only after probe model, target support, pinout and VTref are confirmed.

## G. Reservations, policy and daily use

- [ ] Create admin, user and viewer; role restrictions match UI and API.
- [ ] Reserve now/later, extend and release.
- [ ] Concurrent reserve attempt produces exactly one winner.
- [ ] Waitlist handover and notification work.
- [ ] Reserve-by-tag works.
- [ ] Maintenance/retired states block reservation with a visible reason.
- [ ] Team-restricted target is available only to the team.
- [ ] Target tiles show metadata, capabilities, current/next reservation and correct actions.
- [ ] Calendar uses expected local time.

## H. Operations and release

- [ ] Run complete backend tests, frontend tests/typecheck/build and Playwright smoke at candidate SHA.
- [ ] CI, Windows and Docker jobs pass.
- [ ] Backup database and artifacts; restore into a disposable instance and compare data.
- [ ] Upgrade a representative previous database and verify all core records/workflows.
- [ ] Rehearse rollback and document compatibility limits.
- [ ] Logs contain request IDs but no passwords, tokens or provider keys.
- [ ] Run 10+ browsing users and 3+ concurrent consoles without unacceptable degradation.
- [ ] Resolve Gunicorn runtime/control-path permission warning.
- [ ] Publish approved internal amd64/arm64 image and release notes.

## Findings

| Date | Commit | Host/hardware | Area | Finding | Severity | Status/evidence |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-11-29 | `develop` | Windows server | Install | Docker build, migrations and healthy stack completed after installer fixes | Info | Verified manually |
| 2026-11-29 | `develop` | Raspberry Pi 4 | Agent host | Debian 12/ARM64 prerequisites pass; physical target not yet attached | Info | Inventory captured |