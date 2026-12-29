# TargetHub for VS Code

Command-palette access to a TargetHub server: reserve targets, control power and use a
serial console in a VS Code terminal. It also manages waitlists, sessions, firmware
artifacts and deployments, TCP tunnels, transcript search, teams and usage reports.

| Command | What it does |
| --- | --- |
| `TargetHub: Sign In` | username/password; the token is kept in VS Code SecretStorage |
| `TargetHub: Reserve Target` | reserves an enabled target for 60 minutes |
| `TargetHub: Release Reservation` | releases one of your active reservations |
| `TargetHub: Power Control` | on/off/status/cycle/reset on an active power session |
| `TargetHub: Open Serial Console` | WebSocket pseudo-terminal with automatic long-read REST fallback |
| `TargetHub: Manage Waitlist` | join, inspect or leave the waitlist |
| `TargetHub: Close Session` | close one of your active sessions |
| `TargetHub: Open/Stop Tunnel` | expose an active tunnel session on localhost |
| `TargetHub: Manage Artifacts` | upload, list or delete firmware artifacts |
| `TargetHub: Deploy Firmware` | deploy an artifact or URL to an active deploy session |
| `TargetHub: Transfer Files (FTP/SFTP)` | open/list/upload/download/close reservation-bound file sessions |
| `TargetHub: Start Cortex-Debug Session` | reserve + optional deploy + open gdb tunnel + launch Cortex-Debug |
| `TargetHub: Search Serial Transcripts` | find text in recorded serial output |
| `TargetHub: Show Teams` | show the signed-in user's teams |
| `TargetHub: Show Usage Report` | show a lab usage report (admin) |

Set `targethub.url` (default `http://127.0.0.1:5051`; use `https://` in production).
The extension can also create the matching active session from one of your reservations.
It never stores passwords. Tokens created by VS Code are tracked and revoked on sign-out;
manually entered personal tokens are forgotten locally.

## Debugger workflow

`TargetHub: Start Cortex-Debug Session` performs this flow:

1. Select an active reservation.
2. Optionally deploy firmware from an artifact or URL+SHA256.
3. Open a `gdb` TargetHub session.
4. Start a localhost tunnel to the Agent-side GDB endpoint.
5. Create or update `.vscode/launch.json` with a Cortex-Debug external server configuration.
6. Launch VS Code debugging and clean up tunnel/session when the debug session terminates.

## Develop

```bash
cd vscode-extension
npm install
npm run compile   # tsc -> out/
npm test          # vitest: client, command-handler and pseudo-terminal tests
npm run package   # targethub-vscode.vsix
```

Press F5 in VS Code with this folder open to launch an Extension Development Host.

## Status

REST handlers and the serial pseudo-terminal have unit tests. Packaging produces a standalone
VSIX containing the `ws` runtime dependency.
