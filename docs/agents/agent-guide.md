# Agents: Linux, Raspberry Pi and Windows

An agent runs near hardware or on a gateway that can reach an IP-only target. It connects outbound to
TargetHub and executes only configured serial, tunnel and file-transfer operations for authorized sessions.
The installer uses a protected virtual environment with `pyserial`, `cryptography` and `paramiko`.

An agent is not required for reservation-only targets or server-side DD power.

| | Linux/Raspberry Pi | Windows |
| --- | --- | --- |
| Runtime | Python 3.9+ | Python 3.10+; installer supplies Python 3.12 and pyserial when absent |
| Background process | Hardened `targethub-agent@<instance>.service` | `TargetHub Agent <instance>` Scheduled Task as SYSTEM |
| Config | `/etc/targethub-agent/<instance>.json` mode `0600` | `C:\ProgramData\TargetHub\agent\<instance>.json`, SYSTEM/Administrators |
| Logs | `journalctl -u 'targethub-agent@*'` | `C:\ProgramData\TargetHub\agent\<instance>.log` |
| Serial | `/dev/serial/by-id`, ttyUSB/ttyACM | COM ports |
| Hardware actions | Tunnels and file transfer | Tunnels and file transfer |

## Enroll

1. Open **Admin → Agents** and create a one-time enrollment.
2. Copy the generated command for Linux/Raspberry Pi or Windows.
3. Run it with `sudo` or elevated PowerShell.
4. Wait for online status and resource discovery.

Enrollment tokens are valid for about 30 minutes and are single-use. Treat the whole generated command as a secret until enrollment completes. If it is exposed, revoke it and generate a new enrollment.

For internal HTTP server URLs, generated commands include `--allow-insecure-http` or `-AllowInsecureHttp`. Keep this traffic on the trusted LAN/VPN.

## Windows dependency behavior

The Windows agent installer:

1. Verifies it is running elevated.
2. Detects Python 3.10+.
3. Installs machine-wide Python 3.12 through `winget` when missing, with the official Python installer as fallback.
4. Installs `pyserial`.
5. Downloads and verifies the agent SHA-256.
6. Protects configuration ACLs.
7. Registers an at-startup SYSTEM Scheduled Task with restart-on-failure behavior.

## Resources

Serial resources are discovered automatically. Tunnel and file-transfer resources must be declared in the
protected local Agent configuration. This prevents a user or the Hub from selecting arbitrary devices,
hosts or ports.

Example:

```json
{
  "resources": [
    {"resource_key":"/dev/serial/by-id/usb-example","resource_type":"serial","display_name":"Board console","metadata":{"baudrate":115200}},
    {"resource_key":"tunnel:bbb-ssh","resource_type":"tunnel","display_name":"BBB SSH","metadata":{"host":"192.168.50.21","port":22,"protocol":"ssh","host_key_sha256":"SHA256:<43-base64url-characters>"}},
    {"resource_key":"tunnel:bbb-telnet","resource_type":"tunnel","display_name":"BBB Telnet","metadata":{"host":"192.168.50.22","port":23,"protocol":"telnet"}},
    {"resource_key":"tunnel:stm32-gdb","resource_type":"tunnel","display_name":"STM32 OpenOCD","metadata":{"host":"127.0.0.1","port":3333,"command":["openocd","-f","interface/stlink.cfg","-f","target/stm32f4x.cfg"]}},
    {"resource_key":"ftp:board","resource_type":"ftp","display_name":"Board FTP","metadata":{"host":"192.168.50.30","port":21,"passive_port_min":50000,"passive_port_max":50031,"root":"/firmware"}},
    {"resource_key":"sftp:board","resource_type":"sftp","display_name":"Board SFTP","metadata":{"host":"192.168.50.31","port":22,"root":"/srv/files","host_key_sha256":"SHA256:<43-base64url-characters>"}}
  ]
}
```

Use stable `/dev/serial/by-id` paths on Linux. For Windows, use COM resources reported by the agent.
Tunnel destinations and helper commands come only from the Agent configuration.

Browser `ssh` and `telnet` capabilities use a protocol-aware `tunnel` resource and terminate on the
Agent. The generic `tunnel` capability continues to use raw `targethub tunnel` forwarding for CLI/GDB
use. Browser file sessions use separate `ftp` and `sftp` runtimes. FTP is passive-only and validates every
control/data peer plus the configured inclusive passive-port range. Plain FTP remains disabled even
when a resource exists; a closed lab may opt in only with the protected top-level setting
`"allow_ftp_plaintext_insecure": true`. That opt-in does not change transfer callbacks, which always
require the configured HTTPS TargetHub and reject an HTTP downgrade while terminal-only operations can
retain their separate explicit closed-lab HTTP setting. SFTP pins the host key, resolves one root-relative
POSIX path, opens through a no-clobber temporary path for uploads, verifies the opened object for
downloads, and rejects symlink escapes at operation time. Neither resource metadata contains a username,
password, private key or passphrase.

TCP tunnel streams apply backpressure rather than dropping bytes. One session owns each configured
resource, and disconnect/release closes both the Agent socket and any helper process promptly.
SSH host keys are never trusted on first use. Obtain a stable fingerprint out of band and configure
`host_key_sha256` in `SHA256:<base64>` form. Never disable pinning or put credentials, private keys,
passwords, commands or environment secrets in Hub-managed configuration.

## Service management

```bash
systemctl status 'targethub-agent@*'
sudo systemctl restart targethub-agent@<instance>
sudo journalctl -u targethub-agent@<instance> -f
```

```powershell
Get-ScheduledTask -TaskName 'TargetHub Agent *' | Get-ScheduledTaskInfo
Get-Content C:\ProgramData\TargetHub\agent\<instance>.log -Tail 100
```

## Security

- The server stores only the agent credential hash.
- Agent configuration is ACL/mode protected.
- No general remote shell is provided.
- Operations are checked against reservation/session ownership.
- Private command/API-key metadata is not reported to the server.
- Revoke a credential in the UI when an agent host is retired or compromised.

See [Raspberry Pi](raspberry-pi.md) and [manual verification](../MANUAL_VERIFICATION_CHECKLIST.md).

## Central managed configuration

TargetHub can publish immutable desired revisions for direct tunnels and file-transfer endpoints, or
for approved tunnel/file-transfer profile IDs. Central revisions never contain commands or secrets,
and never replace the local `resources`, `credentials`, `allowed_profiles` or other trust-bearing
config keys. The Hub stores the desired object separately as `managed_config`.

Direct tunnel and file-transfer destinations on private IP ranges can be managed from the Admin UI
without a manual JSON edit. The file-transfer editor asks for the endpoint host, port and root;
SFTP additionally requires a pinned SSH host-key fingerprint, while FTP requires its passive-port
range. Login credentials are entered by the user when a file-transfer session opens.

An optional `managed_tunnel_destinations` list can further restrict direct tunnels to exact
destinations, while `managed_file_destinations` can exact-match approved FTP/SFTP metadata. Local
profiles remain available under Advanced settings for installations that prefer the destination to
remain entirely on the Agent:

```json
{
  "managed_tunnel_destinations": [
    {"host":"192.168.50.21","port":22,"protocol":"tcp"}
  ],
  "allowed_profiles": {
    "gdb-local": {
      "resource_type":"tunnel",
      "host":"127.0.0.1",
      "port":3333,
      "command":["openocd","-f","local.cfg"]
    }
  }
}
```

The heartbeat reports only profile IDs/types and public direct metadata. Commands, environment,
credentials and API keys remain local. The Agent rejects an unapproved destination/profile, duplicate
resource key, version downgrade, altered payload or invalid signature without exposing the managed
route. To stop centrally managed resources while keeping history, publish an empty resource list.

Managed config files, candidates, backups and journals are mode `0600` on POSIX. On Windows, they are
restricted to SYSTEM and Administrators with inheritance disabled. Do not delete a pending journal and
backup pair: on restart the Agent restores an uncommitted generation or resumes an idempotent committed
apply report.

## Browser terminal upgrade and operation

Upgrade the Hub and database first, then reinstall/replace the Agent runtime on rigs that expose
browser SSH/Telnet. Keep the existing Agent identity and local configuration. After restart, confirm
the Agent is online before mapping `ssh` or `telnet` resources to targets.

For each browser connection, the Hub assigns a monotonically increasing terminal generation. That
generation is attached to open, resume, read, write, resize and close operations. The Agent rejects
older operations and serializes generation checks with the actual channel action, preventing a late
disconnect from terminating a newer resumed terminal. Raw tunnel and system-cleanup operations carry
an explicit transport marker; legacy marker-free raw operations remain compatible.

### Read-only or NFS root

`install.sh` supports `--persistent-root`, `--prefix`, `--install-dir`, `--config-dir` and `--unit-dir`.
For image builds, stage under the intended root and activate from the image's normal boot integration
after network and time synchronization. For an image that can be safely remounted during maintenance,
the normal live installer persists the account, unit and 0600 config into the root filesystem before
returning it to read-only. Never leave a production image read-write merely for TargetHub operation.