# TargetHub Project Continuation — 2026-12-28

## Purpose

This document is the authoritative handoff for work after `2026-12-28`. It records what is safe and
deployed, what exists only in the `wip/browser-file-transfer-handoff` branch, which review blocker is
still open, and the ordered plan to finish TargetHub.

Do not merge the WIP branch until the remaining SFTP security blocker is fixed, Shield passes, and the
full release gates pass.

## Git and deployment state

| Item | State |
| --- | --- |
| Safe upstream branch | `develop` at the last completed release plus the adoption playbook |
| Safe documentation commit | `5ea8e4a` |
| Browser transfer branch | `wip/browser-file-transfer-handoff` |
| Kanban task | #11, status `impl` |
| Live Hub database head | `20261228_01` |
| WIP-only migration | `20261228_02_add_file_transfers.py`; **not deployed** |
| Live browser FTP/SFTP | **Not deployed** |
| Live browser SSH/Telnet | Hub and UI deployed |
| Live Agents | RIG-01 and RIG-02 report `0.3.0` and online |
| Raw tunnel | Preserved separately from browser SSH/Telnet |

The live Hub must not be rebuilt with the WIP transfer branch. The WIP code is intentionally preserved
for continuation and review, not released.

## What is complete and already useful

### Core platform

- User authentication, RBAC, invite-only registration and password policy.
- Targets, capabilities, reservations, extensions, release, waitlist and team restrictions.
- Agent enrollment, heartbeat, online/offline state and resource discovery.
- Central signed Agent configuration with versioning, apply state, rollback and audit.
- PostgreSQL persistence and Alembic lifecycle.
- Admin target, Agent, user, team, health-check and report workflows.
- Python SDK/CLI and VS Code extension for the previously released surfaces.

### Serial

- Implemented in browser, API, Agent runtime, SDK and extension.
- Real USB/FTDI serial has been field verified.
- COM4 exists on RIG-01 and RIG-02.
- Reservation/session cleanup releases Agent-side serial ownership.

### Power

- DD is the only supported power provider in the current production model.
- DD endpoint inventory and live API behavior have been tested.
- Destructive real-board power-cycle/reset qualification remains a manual gate.

### Deployment

- Artifact upload, storage, checksum and signed Agent download exist.
- Agent-side deployment commands are locally allowlisted and centrally referenced only by profile ID.
- Real firmware deployment to a physical target remains hardware qualification work.

### Browser SSH and Telnet

- Agent-terminated browser SSH/Telnet is implemented and security reviewed.
- SSH host-key pinning, one-time sealed credentials, reconnect generation fencing, cleanup and no
  terminal transcript are implemented.
- Existing raw `tunnel` behavior remains separate and unchanged.
- Direct SSH from RIG-02 to the board succeeds.
- Browser SSH hardware qualification is blocked by a host-key fingerprint mismatch at the target
  configuration step. The fingerprint must be transferred machine-readably, confirmed, and retested.
- Port 23/Telnet was not reachable on the current board during the last check.

### Agent upgrades

- RIG-01 and RIG-02 were upgraded in place and report Agent `0.3.0`.
- Existing Agent identities, credentials and COM resources were preserved.
- A one-file Windows upgrade path and diagnostics are present on `develop`.

## Browser FTP/SFTP WIP state

### Implemented in the WIP branch

- Durable `file_transfers` and quota usage migration `20261228_02`.
- Reservation/session/owner/Agent/resource-bound transfer APIs.
- Shared persistent Hub spool volume and restart reconciliation.
- Global, per-user and per-Agent byte/active quotas.
- Atomic transfer and download claim state transitions.
- One-time Agent-specific FTP/SFTP credential envelope.
- Separate FTP and SFTP Agent runtimes.
- FTP explicit plaintext opt-in.
- SFTP host-key pin, configured root and no-symlink checks.
- Browser file list, upload and one-time download panel.
- Hub scheduler cleanup for stale/expired transfers.
- Agent session close and idle cleanup.
- Upload/download limits, SHA-256 validation, bounded streaming and no terminal transcript.
- Target/Agent capability naming and admin configuration surfaces.
- Rollout and rollback documentation.

### Tests run

The builder reported:

- 112 focused backend tests passed.
- 89 frontend tests passed.
- focused release fix pass: 80 transfer/security/concurrency/compatibility tests passed.
- 46 transfer tests plus 44 tunnel/terminal compatibility tests passed during the first Shield pass.

Ruff, Python compile, TypeScript/Vite, strict MkDocs and diff checks passed for the recorded WIP
checkpoints. A complete full-release run must be repeated after the final blocker is fixed.

### Remaining security blocker — do not merge until fixed

Shield found and reproduced one remaining SFTP problem:

> An outside-root SFTP handle can remain usable after an attacker swaps a path/symlink and restores
> the visible path.

The current checks occur before, around and after `sftp.open(...)`, but an adversarial SFTP server
can make the path appear safe again while the already-open handle points to a different object. This
is a check/use race and must be treated as a root escape.

Required resolution:

1. Reproduce the exact probe as a committed deterministic test in
   `backend/tests/test_agent_file_transfer_runtime.py`.
2. Bind the transfer to the opened file object identity, not only the pathname.
3. Reject a handle unless its server-visible identity proves it is the previously lstat'd object
   inside the resolved root.
4. If Paramiko SFTP cannot provide enough object identity/no-follow guarantees for the target, fail
   closed: reject the SFTP operation and close the channel rather than relying on a post-open path
   check.
5. Re-run download and upload swap probes for existing files, missing leaf files, parent directory
   swaps and symlink restoration.
6. Repeat Shield review. A functional test pass without the adversarial race test is insufficient.

### Other manual gates for file transfer

- Real FTP appliance/server.
- Real SFTP server.
- Passive NAT/firewall port range.
- Windows Agent passive FTP behavior.
- Linux Agent passive FTP behavior.
- Large file/backpressure and interruption tests.
- Browser download behavior across supported browsers.
- Multi-worker shared-volume restart test in the actual deployment topology.

## Capability naming decision

Use these distinct names:

1. **Serial Console**
2. **Power Control**
3. **SSH Terminal — Browser**
4. **Telnet Terminal — Browser**
5. **SFTP Files — Browser**
6. **FTP Files — Browser**
7. **Raw TCP Tunnel — Advanced**
8. **Debugger Tunnel — GDB/J-Link**
9. **Deploy**

Keep the raw tunnel and browser protocols separate. A resource's display name must not imply browser
behavior while its capability type remains `tunnel`.

## Current completion plan

### Slice 1 — finish and qualify browser transfer

1. Fix the SFTP handle/path race.
2. Make Shield pass.
3. Run full backend, frontend, SDK-unchanged, extension-unchanged, strict docs and migration tests.
4. Run Inspector and Ranger reviews.
5. Commit only approved changes on the WIP branch.
6. Take a database/spool backup.
7. Deploy migration `20261228_02` only to a canary Hub.
8. Use one synthetic SFTP target, then one synthetic FTP target.
9. Verify one-time download, quota, cleanup, restart and wrong-owner cases.
10. Qualify real hardware/protocol servers.

### Slice 2 — CLI parity

Add Python SDK/CLI open, list, upload, download and close operations for FTP/SFTP:

- keep credentials off argv;
- support secure input prompts or environment/file input;
- stream files instead of buffering;
- return checksum and transfer state;
- preserve existing `targethub tunnel` behavior;
- add client and CLI tests.

### Slice 3 — VS Code extension and Cortex-Debug

Priority workflow:

1. Select target/reservation from VS Code.
2. Restricted file-transfer and debugger workflows.
3. Reserve/open `gdb` capability.
4. Start a TargetHub raw tunnel to the Agent-local J-Link GDB server.
5. Generate or update a Cortex-Debug launch configuration.
6. Start Cortex-Debug through the TargetHub-owned local port.
7. Tear down tunnel/session when debugging stops, extension deactivates or reservation ends.
8. Surface Agent/HW failures without exposing the target's private IP or credentials.

Do not implement a custom replacement for Cortex-Debug. Integrate with it.

### Cross-project hardening

- Finish browser SSH/Telnet real hardware qualification.
- Finish DD destructive power qualification.
- Qualify firmware deployment on a real target.
- Qualify raw GDB/OpenOCD.
- Qualify J-Link + Cortex-Debug on the intended probe/board.
- Add Windows Agent COM/USB/J-Link reboot qualification.
- Add Linux Agent J-Link/USB qualification.
- Verify public TLS or approved internal TLS.
- Run clean CI and release checks.
- Produce internal image/package release rather than source-only rollout.
- Add scheduled backup retention and operational diagnostics.

## Explicitly out of scope for the next completion step

- SSO.
- Unlimited arbitrary filesystem access.
- Browser free-form command execution.
- Hub-selected arbitrary hosts, ports or local helper commands.
- Direct public exposure of FTP/Telnet.
- Replacing raw tunnels.
- Claiming physical/network bypass is impossible when users have direct subnet or Agent-host access.

## Important operating rule

For strict reservation exclusivity, ordinary users must not have interactive access to the dedicated
Agent/gateway host or direct access to the board VLAN. TargetHub protects the path it manages; VLAN,
firewall, RDP/SSH and debugger-device restrictions protect the alternate paths.

## Validation update — 2026-12-29

The outstanding implementation blockers from the 2026-12-28 handoff were exercised and validated on
`develop` with the current source state.

- Backend full suite: `435 passed, 10 skipped, 1 deselected`.
- Focused migration lifecycle: `backend/tests/test_migrations_lifecycle.py` passed (`7 passed`).
- Focused Agent enrollment/build identity: `backend/tests/test_agent_enrollment.py` passed (`18 passed`).
- Focused Windows installer + SFTP runtime checks passed in local venv (`13 passed, 6 skipped`).
- Frontend tests/build passed in `node:22-alpine` (`89 passed`, production build successful).
- VS Code extension tests/compile/package passed in `node:22-alpine` (`24 passed`, VSIX produced).
- SDK Python tests passed (`36 passed`) after editable install in `.venv`.
- Ruff check passed for backend/tests/tools/sdk and strict MkDocs build passed.
- Runtime-only `npm audit --omit=dev` returned `0 vulnerabilities` for frontend and VS Code extension.

## Validation update — 2026-12-29 (release-prep follow-up)

Final release-prep verification was re-run from `develop` after lint normalization updates.

- Commit baseline revalidated from `88169ef` and follow-up commit recorded in this handoff.
- Backend full suite: `435 passed, 10 skipped, 1 deselected`.
- Backend focused safety set (migration lifecycle + windows installer + sftp runtime + enrollment):
  `38 passed, 6 skipped`.
- Frontend tests/build in `node:22-alpine`: `89 passed`, production build successful.
- VS Code extension tests/compile/package in `node:22-alpine`: `24 passed`, compile successful,
  VSIX produced.
- SDK Python tests: `36 passed`.
- Ruff backend check: passed after import-order normalization across Alembic files.
- Strict MkDocs build: passed.
- `git diff --check`: passed.

Remaining manual hardware/infrastructure gates before production remain unchanged:

- Public/internal trusted HTTPS endpoint and Agent trust-chain verification in live environment.
- Real FTP/SFTP server qualification (including passive range/network policy in target topology).
- Real J-Link + Cortex-Debug end-to-end board qualification.
- Physical DD destructive power checks and debugger/file-transfer outcomes.
- Live canary rollout/rollback evidence and final operations sign-off.

Notes:

- Host Node remains `v18.19.1`; frontend/extension validation requiring Vite/Vitest/vsce was executed
  in Node 22 containers for parity with supported tooling.
- This update does not claim public TLS issuance or real-hardware qualification completion; those remain
  explicit manual release gates.

## Handoff order for the next agent

1. Checkout `wip/browser-file-transfer-handoff`.
2. Read this file, the Kanban #11 plan and the rollout document.
3. Reproduce the remaining SFTP handle/path-swap probe.
4. Fix only that blocker first.
5. Ask Shield to re-review.
6. Do not start Slice 2 or Slice 3 until Inspector and Ranger approve Slice 1.
7. Update this document with the new commit, tests and hardware evidence.
