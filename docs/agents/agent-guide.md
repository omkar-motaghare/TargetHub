# Agents: Linux, Raspberry Pi and Windows

An agent runs near hardware or on a gateway that can reach an IP-only target. It connects outbound to TargetHub and executes only configured serial, power, deployment and tunnel operations for authorized sessions.

An agent is not required for reservation-only targets or server-side DD/HTTP power.

| | Linux/Raspberry Pi | Windows |
| --- | --- | --- |
| Runtime | Python 3.9+ | Python 3.10+; installer supplies Python 3.12 and pyserial when absent |
| Background process | Hardened `targethub-agent@<instance>.service` | `TargetHub Agent <instance>` Scheduled Task as SYSTEM |
| Config | `/etc/targethub-agent/<instance>.json` mode `0600` | `C:\ProgramData\TargetHub\agent\<instance>.json`, SYSTEM/Administrators |
| Logs | `journalctl -u 'targethub-agent@*'` | `C:\ProgramData\TargetHub\agent\<instance>.log` |
| Serial | `/dev/serial/by-id`, ttyUSB/ttyACM | COM ports |
| Hardware actions | GPIO, deployment commands, tunnels | Deployment commands, tunnels |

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

Serial resources are discovered automatically. Power, deployment and tunnel resources must be declared in the protected local agent configuration. This prevents a user or the hub from selecting arbitrary devices, commands, hosts or ports.

Example:

```json
{
  "resources": [
    {"resource_key":"/dev/serial/by-id/usb-example","resource_type":"serial","display_name":"Board console","metadata":{"baudrate":115200}},
    {"resource_key":"power:relay1","resource_type":"power","display_name":"Board relay","metadata":{"backend":"gpiod","chip":"gpiochip0","line":17,"active_low":true}},
    {"resource_key":"deploy:stm32","resource_type":"deploy","display_name":"STM32 ST-Link","metadata":{"command":["st-flash","--reset","write","{artifact}","0x08000000"],"timeout":300}},
    {"resource_key":"tunnel:bbb-ssh","resource_type":"tunnel","display_name":"BBB SSH","metadata":{"host":"192.168.50.21","port":22}},
    {"resource_key":"tunnel:stm32-gdb","resource_type":"tunnel","display_name":"STM32 OpenOCD","metadata":{"host":"127.0.0.1","port":3333,"command":["openocd","-f","interface/stlink.cfg","-f","target/stm32f4x.cfg"]}}
  ]
}
```

Use stable `/dev/serial/by-id` paths on Linux. For Windows, use COM resources reported by the agent. Deployment commands are local allowlisted argument arrays; `{artifact}` is replaced only after checksum verification. Tunnel destinations and helper commands come only from the agent configuration.

Only a capability of type **SSH / Telnet / GDB tunnel** (`tunnel`) uses `targethub tunnel`.
The separate `ssh`, `telnet`, `ftp` and `network` types use server-side network provider families.

TCP tunnel streams apply backpressure rather than dropping bytes. One session owns each configured
resource, and disconnect/release closes both the Agent socket and any helper process promptly.

## Power through DD from an Agent fallback

When only an Agent can reach DD, declare a local `power` resource with `backend: "dd"` and reference
the API key by environment-variable name. Never store the key in JSON. Plain HTTP with an API key
requires explicit `"allow_insecure_http": true` and must be limited to a trusted lab network. Cycle/reset
aborts before ON unless OFF has been confirmed.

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

### Read-only or NFS root

`install.sh` supports `--persistent-root`, `--prefix`, `--install-dir`, `--config-dir` and `--unit-dir`.
For image builds, stage under the intended root and activate from the image's normal boot integration
after network and time synchronization. For an image that can be safely remounted during maintenance,
the normal live installer persists the account, unit and 0600 config into the root filesystem before
returning it to read-only. Never leave a production image read-write merely for TargetHub operation.