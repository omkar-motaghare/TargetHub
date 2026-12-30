# Using TargetHub

This guide is for engineers who use the lab. Your administrator either gives you an account directly or
sends a one-time TargetHub invitation URL. There is no open public signup.

If you receive an invitation, open it, check the locked e-mail, display name and role, then choose a
username and password. A registration link works once and cannot be used after it is accepted, revoked or
expired; ask the administrator for a new invitation if that happens. Accounts created directly by an admin
have a temporary password that should be changed under **Account** after the first sign-in.
Passwords must be at least 8 characters and include an uppercase letter, a number and a special
character. Single and double quotes are accepted.

TargetHub does not send the invitation by e-mail. Your administrator copies the URL and sends it through
an approved team channel. Keep the URL private because anyone holding it can accept that specific
invitation before it expires.

## Roles

| Role | Can |
| --- | --- |
| **viewer** | See targets, availability and the calendar. Cannot reserve. |
| **user** | Everything a viewer can, plus reserve, join waitlists, open sessions and use consoles, power and deploy on **their own** reservations. |
| **admin** | Everything, plus manage targets, agents, users, policy, webhooks; force-release any reservation; read the audit log. |

## Finding a board: Targets

The **Targets** page shows every board with a live state:

- **Available**: free now.
- **Reserved**: someone has it; you see who and until when, and how many people are waiting.
- **Ending soon**: the current reservation ends within the warning window.
- **Maintenance** / **Retired**: an admin has taken it out of service (the reason is shown).

Filter by **tag** (for example `stm32`, `rack-2`, `nightly`) or by state. Each card lists its capabilities
(serial, power, deploy). A capability marked *simulated* has no real hardware behind it.

## Teams

An admin can reserve some boards for a team. Those boards show their team; if you are not a member, reserving
or joining the waitlist is refused with the team name, and you can ask an admin to add you
(`targethub teams` lists your teams).

## Reserving

- **Reserve**: choose a duration (or a later start time, up to the policy's advance-booking limit) and an
  optional note so colleagues know what you are doing.
- **Reserve any with tag**: when you just need "an STM32 board", pick a tag and TargetHub gives you the
  first free target that has it.
- **Join waitlist**: if the board is busy, join the queue. When it is released, the first person in line
  gets the reservation automatically and a notification. Waitlist entries expire after the policy's
  waitlist lifetime (24 h by default).

Your administrator's **policy** may limit the maximum duration, how far ahead you can book and how many
reservations you can hold at once. The reserve dialog tells you the limits.

## My reservations

From **Reservations** you can:

- **Open a session** for a capability (serial console, power, deploy).
- **Extend** your reservation, within the maximum duration. If others are waiting, extending may be
  blocked by policy so the board is not held indefinitely.
- **Release** the board as soon as you are done; the next person in the waitlist gets it.
- See and leave your **waitlist** entries.

A reservation ends automatically at its end time. You receive an "ending soon" notification beforehand
(10 minutes by default). When it ends, open sessions are closed and serial ports released on the agent.

## Sessions

A session is your exclusive handle on one capability of a reserved target. Only the reservation owner
can open or use it.

### Serial console

The console is a real terminal in your browser (keyboard input goes straight to the board; paste works).

- Output that arrives while you are not looking is buffered and appears when you return.
- **Clear** clears the screen, **Download** saves the full transcript (input and output, timestamped on the
  server), **Reconnect** re-attaches after a network drop.
- Transcripts are kept for the policy's retention period (30 days by default) and are also available
  from the session page later.

### Searching transcripts

Find the session in which a board printed something: `targethub grep "kernel panic" --days 14 --target BOARD-7`
lists matching lines with the session id, so you can open the full log with `targethub log <session-id>`.
The API is `GET /api/v1/transcripts/search?q=...`. It searches console output of your own sessions
(admins can add `all_users=true`; `include_input=true` also searches what was typed). Matching ignores case and
colour codes and finds text even when it was split across stored chunks. At most 200 sessions and 100 matches
are returned per search.

### Browser SSH and Telnet terminals

Select the active SSH or Telnet capability from the reservation. For SSH, first choose a **Login flow**:

- **Provide credentials before connect** (existing flow): enter username and either a password or
  PEM/OpenSSH private key plus optional passphrase.
- **Use target login prompt**: TargetHub opens SSH with username only, then you type login/password
  in the terminal prompt shown by the target.

Credential values are cleared immediately and never stored. The Agent verifies its configured SHA-256
host-key pin; there is no trust-on-first-use override. Telnet login is entered in the target prompt.

The Agent must be the matching latest runtime. In **Admin → Agents**, the administrator first configures
an SSH/Telnet resource with the private target host/port and, for SSH, its pinned fingerprint, then
maps that resource to the target capability. You do not enter the target IP in the session.

The xterm console supports resize, clear and disconnect. Short interruptions attempt six resume-only
reconnects without replaying credentials. After the bounded channel grace expires, re-enter SSH
credentials. Scrollback is browser-memory only: no terminal transcript, download or search exists.
FTP and SFTP have a separate browser file manager and do not use the terminal transcript.

### Browser FTP and SFTP file manager

Open an `FTP files` or `SFTP files` session from the active reservation. Enter only the target account
username and password, or a username/private key/passphrase for SFTP. The fields are cleared immediately
after the one-time connect request. The browser never receives or connects to the board host/port.

Use the path table to enter directories, upload one file, or download one file. Downloads are delivered
once: after a browser claim, refresh/retry cannot replay the same transfer, because the Hub intentionally
consumes it atomically. Start another download if the connection was interrupted. Transfer size, active
count and expiry are bounded; an explicit disconnect, reservation end or Agent loss releases all pending
spool state.

### Raw SSH, Telnet and debugger tunnel

Some boards offer SSH or Telnet over the network, or a debug probe offers a GDB server. TargetHub
forwards these through the lab agent, so you reach the board without any network access to it. Open the
session, then on your computer (one-time setup: `pip install targethub-sdk websockets`, then
`targethub login`):

This forwarding is available only from a **Tunnel** capability and remains unchanged for CLI/GDB use.
Use the separate browser **SSH** and **Telnet** capabilities for xterm sessions.

```bash
targethub tunnel <session-id> --local-port 2222      # leave running
ssh -p 2222 root@127.0.0.1                           # in another terminal

ssh -o ProxyCommand="targethub tunnel <session-id> --stdio" root@board   # or a single command

targethub tunnel <session-id> --local-port 3333      # debugger
(gdb) target remote :3333                            # in gdb; VS Code: "miDebuggerServerAddress": "localhost:3333"
```

The session page shows these commands with your session id filled in. Only you can use the session, one
connection at a time. When the connection ends the command waits for the next one, and everything stops
when the reservation ends.

### Power

**Power on / off / cycle / status**. Disruptive operations ask for confirmation. With a DD power system,
*cycle* and *reset* both mean OFF, wait a few seconds, ON (DD only switches power; there is no reset
line). The result says whether the device **confirmed** the new state. *Accepted, not confirmed yet*
means the DD server published the command but the relay has not reported back. Check status again before
assuming the board is off.

### Deploy firmware

You can deploy in two ways. **Upload the firmware to TargetHub** (recommended): in the deploy session choose *Upload a file* and pick the firmware (or pick one you uploaded earlier), and TargetHub stores
it and computes its SHA-256, and the agent downloads it through a short-lived signed link. From the command line:
`targethub artifact upload fw.bin`, then `targethub deploy <session-id> --artifact-id <id>`, or in one step
`targethub deploy <session-id> --file fw.bin`. Or **give an artifact URL** (HTTPS) and its SHA-256. The agent downloads it, verifies the checksum and runs the
flashing command the administrator configured for that board. The output of the flashing tool is shown
when it finishes. Long deployments run in the background; the page polls until they are done.

## Notifications

The bell in the header shows reservation granted (from the waitlist), ending soon, expired, released by an
admin and similar events. Your team may also receive them in Slack or Teams.

## Calendar

**Calendar** shows everyone's bookings for the coming days, so you can plan a later reservation.

Below the timeline, **Queued demand** shows visible waitlist pressure grouped by target:

- queue order and requested durations,
- who currently holds the target (if active),
- an **approximate** next-available time.

The ordering comes from the server queue and may change as reservations end, cooldown policy applies,
or the scheduler processes entries.

## Account and API tokens

**Account** (click your name) lets you change your password, sign out everywhere, and create **personal
API tokens** (`thp_…`) for scripts, the CLI, VS Code and CI. A token acts as you with your role; it is
shown once, can expire, and can be revoked at any time. Prefer a token per machine or pipeline.

## Command line and VS Code

```bash
pip install "targethub-sdk[console] @ git+https://github.com/omkar-motaghare/TargetHub#subdirectory=sdk/python"
export TARGETHUB_URL=https://hub.example.com
targethub login --username alice          # stores an API token for this machine
targethub targets --free
targethub reserve STM32-01 --minutes 60 --wait
targethub open <reservation-id> serial
targethub console <session-id>            # interactive console in your terminal
targethub release STM32-01
```

The VS Code extension has the same workflow from the command palette (*TargetHub: …*). See
[CLI, SDK and CI](../automation/ci-hil.md) and the [extension README](https://github.com/omkar-motaghare/TargetHub/tree/develop/vscode-extension).

## Etiquette that keeps a shared lab working

- Reserve for what you need, write a note, release early.
- Never unplug or rewire a board that is reserved by someone else; ask the admin to put it in maintenance.
