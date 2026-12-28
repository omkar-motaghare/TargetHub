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
- [ ] Other machines on the trusted LAN can open `http://<server-ip>:5051/app`.
- [ ] `.env` ACL/mode prevents ordinary users from reading secrets.
- [x] 0.1.0 PostgreSQL backup restores into an isolated 0.2.0 database with all 3 users preserved;
      migration and readiness checks pass. The latest browser-terminal migration is `20261228_01`.
- [x] Existing `targethub02` Linux source stack backed up, rebuilt and migrated to `20261228_01`;
      database readiness and the live terminal WebSocket authentication path passed.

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
- [x] Raspberry Pi 5 Yocto 5.0.15 read-only-NFS host enrolled with a hardened persistent systemd service.
- [x] Agent reports online 0.2.0 within about 15 seconds.
- [ ] Stop service; server marks offline within about 45 seconds.
- [x] Reboot Pi twice; agent returns online automatically with stable credential and SSH host key.
- [x] Stable `/dev/serial/by-id` resource is reported and mapped to a target.
- [x] Browser/operation console accepts input and records 958 bytes of real board output.
- [ ] Full buffering, reconnect, paste and special-key behavior is field verified.
- [x] Session/reservation end releases the serial port for an independent reopen.
- [x] CLI SSH tunnel completes an authenticated command through Agent → Pi port 22.
- [ ] DD power operation is verified against the live endpoint.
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
- [ ] Browser SSH works with password and encrypted private key while the configured host-key pin matches.
- [ ] Browser SSH rejects a wrong pin; no trust-all override exists.
- [ ] Browser Telnet renders target login and performs PTY/NAWS resize.
- [ ] Short network loss resumes without replaying credentials; after grace, SSH requires re-entry.
- [ ] A stale resume/close/read/write/resize cannot affect a newer browser connection generation.
- [ ] Explicit session close, release, expiry and Agent restart close or isolate the old terminal.
- [ ] Browser terminal has no transcript, download, FTP, SFTP or SCP path.
- [ ] Explicit close, release and expiry remove the Agent-side terminal channel.
- [ ] Secret/output sentinel strings are absent from operation status, DB payloads, audit and logs.
- [ ] Non-owner cannot open the tunnel.
- [ ] Releasing/expiring reservation closes the tunnel.
- [ ] Direct-IP bypass limitations are documented; network isolation is used for true enforcement.
- [ ] FTP browse/upload/download works on the physical rig; passive data ports are fixed and bounded.
- [ ] SFTP browse/upload/download works with the pinned host key and rejects traversal/symlink probes.
- [ ] Wrong-owner and duplicate download claims fail; a retry after disconnect cannot replay bytes.
- [ ] Session close, reservation expiry and Agent loss remove spool/quota state and close Agent channels.
- [ ] Hub worker restart preserves ready download state on the shared spool and never revives partial/claimed data.
- [ ] Transfer sentinel credentials, paths and bytes are absent from operation/audit/log transcript records.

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
- [ ] Maintenance/retired states block reservation with a visible reason.
- [ ] Team-restricted target is available only to the team.
- [ ] Browser reaches an Agent-host HTTP tunnel through its local forwarded port.
- [ ] FTP control/data transfer works, or is explicitly replaced by SFTP until protocol-aware passive ports exist.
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
- [x] Resolve Gunicorn runtime/control-path permission warning.
- [ ] Publish approved internal amd64/arm64 image and release notes.
- [x] Backend 399 tests, frontend 83 tests, SDK 29 tests, extension 18 tests, production frontend build,
      Ruff, migration and diff checks
      pass at the candidate checkout. SDK, extension and real Agent/browser terminal qualification remain
      release/manual gates as documented.

## Findings

| Date | Commit | Host/hardware | Area | Finding | Severity | Status/evidence |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-11-29 | `develop` | Windows server | Install | Docker build, migrations and healthy stack completed after installer fixes | Info | Verified manually |
| 2026-11-29 | `develop` | Raspberry Pi 4 | Agent host | Debian 12/ARM64 prerequisites pass; physical target not yet attached | Info | Inventory captured |
| 2026-11-30 | `4d74462` | Raspberry Pi 5 / Yocto | Agent | Persistent Agent, FTDI serial, 0600 config, J-Link USB discovery, port release, SSH tunnel and two reboot recoveries passed | Info | Verified |
| 2026-11-30 | `4d74462` | 0.2.0 lab server | Upgrade | 0.1.0 PostgreSQL backup restored/migrated to 0.2.0; three users preserved and old volume retained for rollback | Info | Verified |
| 2026-11-30 | `4d74462` | Pi external services | Blocker | NTP/DNS has zero successful packets; HTTP is explicit closed-lab mode until HTTPS clock validation works | High | Pending network |
| 2026-11-30 | `4d74462` | DD / J-Link | Blocker | Authoritative DD PDF/live endpoint and ARM64 J-Link tools/Commander Script are unavailable | High | Pending external inputs |