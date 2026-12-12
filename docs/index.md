# TargetHub documentation

TargetHub lets an embedded team reserve and safely use shared physical or IP-accessible targets. Each team operates its own server instance and may attach Linux, Raspberry Pi or Windows agents for serial, relays, deployment tools and restricted network tunnels.

## Start here

| Goal | Guide |
| --- | --- |
| Understand current maturity and blockers | [Current project status](project-status.md) |
| Install a Windows or Linux server | [Installation](getting-started/install.md) |
| Perform the first end-to-end lab test | [First-time lab test](getting-started/first-lab-test.md) |
| Use TargetHub as an engineer | [User guide](user-guide/using-targethub.md) |
| Add users, targets, teams and policy | [Administration](admin-guide/administration.md) |
| Enroll Linux, Raspberry Pi or Windows hardware hosts | [Agent guide](agents/agent-guide.md) |
| Prepare a Raspberry Pi | [Raspberry Pi](agents/raspberry-pi.md) |
| Use TargetHub from scripts and CI | [CLI, SDK and CI](automation/ci-hil.md) |
| Upgrade, back up or troubleshoot | [Upgrade](operations/upgrade.md) · [Backup](deployment/backup.md) · [Troubleshooting](operations/troubleshooting.md) |
| Qualify real hardware | [Manual verification checklist](MANUAL_VERIFICATION_CHECKLIST.md) |

## Deployment patterns

- **Reservation-only target:** no agent required. TargetHub coordinates ownership but cannot prevent direct-IP bypass.
- **Server-side power target:** DD or HTTP power runs on the server; no agent required.
- **Full embedded target:** an agent provides serial, relay power and deployment tools.
- **IP-only enforced target:** a gateway agent on the target network provides a reservation-bound SSH/Telnet tunnel.
- **Debug target:** an agent starts OpenOCD or J-Link GDB Server and forwards the session-bound GDB port.

The default internal deployment uses the server IPv4 address and standard TCP port 80. Keep it on a trusted
organizational LAN/VPN and do not expose it publicly. The container-internal API port remains 8000.