# First-time lab test

This walkthrough is for a new tester with no TargetHub experience. The current corporate-network
browser URL is `http://targethub.10-91-123-145.nip.io`; it uses the standard HTTP port so corporate
proxy/firewall policies do not block the nonstandard port. Direct lab access remains available at
`http://10.91.123.145:28765`. The Pi-side Agent URL is `http://192.168.3.100:28765`.
Substitute your server address if you are testing another installation.

## 1. Confirm that the server is reachable

From a computer on the lab network:

```text
http://targethub.10-91-123-145.nip.io/app
```

If the page does not load, run these commands on the TargetHub server:

```bash
cd /home/omkar_motaghare/TargetHub
docker compose ps
curl http://targethub.10-91-123-145.nip.io/health/live
curl http://targethub.10-91-123-145.nip.io/health/ready
```

Expected:

- both `api` and `db` are healthy;
- `/health/live` returns `{"status":"ok"}`;
- `/health/ready` returns `{"status":"ready","database":"ok"}`.

Do not use `http://localhost:28765` from another computer. `localhost` always means that other
computer, not the TargetHub server.

## 2. Sign in as an administrator

An existing installation already has an administrator. The current lab account is:

- username: `admin`
- password: supplied separately by the lab owner

If the administrator password is not known, recover it on the TargetHub server:

```bash
cd /home/omkar_motaghare/TargetHub
scripts/reset_admin_user.sh       # list users
scripts/reset_admin_user.sh reset admin
```

The reset command prints a new random password. It also signs out the old admin sessions.
Do not paste the password into chat, tickets or screenshots.

On a completely new installation, the installer prints a one-time bootstrap token. Open `/app`,
enter that token and create the first administrator.

## 3. Create a normal tester account

Use **Admin → Users**. There are two supported ways:

### Direct creation

Fill in:

- username;
- e-mail/display name (optional);
- initial password;
- role `user`.

Give the credentials directly to the tester. The tester should change the password under **Account**.

### Invitation link (recommended)

1. Select **Invite a user**.
2. Enter the tester's e-mail, display name and role.
3. Choose the expiry.
4. Select **Create invitation**.
5. Copy the one-time URL and send it only to the intended person.

The tester opens the link, confirms the locked e-mail/role, chooses a username and password, and is
signed in. The link cannot be reused after acceptance and can be revoked by an administrator.
There is no open public signup.

## 4. Check the laboratory status

As administrator:

1. Open **Admin → Overview**.
2. Verify that the page has no blocking configuration warnings.
3. Open **Admin → Agents**.
4. Expected current lab Agent:
   - name: `raspberrypi5-production`;
   - status: online;
   - host: `raspberrypi5`;
   - version: `0.2.0`.
5. Expand its resources. The current Pi should report:
   - one stable FTDI serial resource;
   - `tunnel:raspberrypi5-ssh`;
   - GPIO chips and USB devices.

If the Agent is offline:

```bash
ssh root@192.168.3.251
systemctl status 'targethub-agent@*'
systemctl is-enabled 'targethub-agent@*'
journalctl -u 'targethub-agent@*' -n 100 --no-pager
```

Do not restart or re-enroll until the service status/log has been captured.

## 5. Check the current target

Open **Admin → Targets**. The current lab target is:

- name: `PI5-FTDI-BOARD-01`;
- status: available;
- capability: `Serial console`;
- capability: `SSH tunnel`.

If you are adding another target:

1. Select **Add target**.
2. Enter a unique name and optional lab/location/tags.
3. Add one capability at a time.
4. For an Agent capability, select the Agent and its exact reported resource.
5. Save, then check that the target has no configuration warning.

For this Pi, use the stable `/dev/serial/by-id/...` resource, not `/dev/ttyUSB0`.

## 6. Reserve the board as a normal user

Sign out of the admin account and sign in as the normal tester account.

1. Open **Targets**.
2. Find `PI5-FTDI-BOARD-01`.
3. Select **Reserve**.
4. Choose a short duration, such as 30 minutes.
5. Open **Reservations** and confirm that the reservation is active and owned by the tester.

Expected access rules:

- only the reservation owner can open a session;
- another user can see the reservation but cannot operate the target;
- releasing or expiring the reservation closes its sessions.

## 7. Test the serial console

1. In **Reservations**, select **Open session** for **Serial console**.
2. Select **Open** in the session page if a separate open action is shown.
3. Wait for the terminal.
4. Observe board output.
5. Type a harmless command/input expected by the board.
6. Select **Download** and verify the transcript contains the output.
7. Close the session.
8. Release the reservation.

Expected:

- only this reservation can read or write the serial port;
- output is visible in the browser;
- the transcript can be downloaded;
- after close/release, another reservation may use the port.

Do not assume that an arbitrary carriage return is harmless for every board. Confirm the connected
board's safe test input with the hardware owner before typing.

## 8. Test the SSH tunnel

The target offers an SSH tunnel to the Pi's own SSH service. This is a protocol/path test for
TargetHub; do not treat it as board SSH unless the target itself provides an SSH server.

On the tester's computer:

```bash
python3 -m pip install --user "targethub-sdk[console] @ git+https://github.com/omkar-motaghare/TargetHub#subdirectory=sdk/python"
export TARGETHUB_URL=http://targethub.10-91-123-145.nip.io
targethub login --username <tester-username>
```

Reserve the board, then open an **SSH tunnel** session and copy its session ID:

```bash
targethub sessions
targethub tunnel <session-id> --local-port 2222
```

Keep that command running. In another terminal:

```bash
ssh -p 2222 <pi-user>@127.0.0.1
```

Expected:

- the TCP connection is made through TargetHub, not directly to the Pi IP;
- closing the tunnel command or reservation closes the Pi-side connection;
- a second simultaneous local connection is refused for the same tunnel session.

If you do not have valid Pi credentials, the SSH protocol handshake is still proof that the tunnel
path works, but the final login will fail. Stop there and record the exact result.

## 9. What to record when something fails

For each issue, record:

1. date and time;
2. browser/OS;
3. TargetHub version;
4. page/action;
5. exact message and screenshot;
6. target, reservation and session IDs;
7. `X-Request-ID` from the browser/network request, if shown;
8. relevant Agent state.

On the server:

```bash
docker compose ps
docker compose logs --since 30m api
```

On the Pi:

```bash
systemctl status 'targethub-agent@*'
journalctl -u 'targethub-agent@*' --since '-30 minutes' --no-pager
```

Never include `.env`, passwords, Agent credentials, invitation URLs or API tokens in a report.

## 10. Current known field gaps

These are real limitations, not setup mistakes:

- DD power has not been tested against the authoritative DD API or a live DD endpoint.
- no real GPIO relay is wired, so power polarity/cycle is unverified;
- the J-Link is detected on USB but ARM64 SEGGER software and a board Commander Script are absent;
- the Pi cannot currently reach external NTP/DNS, so its clock is stale and HTTPS Agent enrollment remains blocked;
- Windows Agent, public TLS certificates, Telnet/FTP on a real target and real firmware flashing still
  require field tests.

Use the [manual verification checklist](../MANUAL_VERIFICATION_CHECKLIST.md) for the complete acceptance list.
