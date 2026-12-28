# Installation

TargetHub is installed once per team. The server contains the web UI, API, PostgreSQL database and artifact storage. Agents are optional and are installed only on machines that need to reach serial ports, relays, flashing tools or restricted network services.

## Supported server hosts

| Platform | Supported path |
| --- | --- |
| Windows 10/11 | Docker Desktop with WSL 2; installed automatically by `scripts\install.ps1` |
| Debian 12 | Docker Engine/Compose; installed automatically by `scripts/install.sh` |
| Ubuntu 22.04/24.04 | Docker Engine/Compose; installed automatically |
| Raspberry Pi OS Bookworm 64-bit | Docker Engine/Compose; suitable for a small instance, preferably with SSD |

Recommended minimum: 2 CPU cores, 4 GB RAM and 10 GB free disk. Use wired networking and a stable DHCP reservation or static address for a permanent server.

The default internal URL is `http://<server-ip>:5051`. Keep it on a trusted organizational LAN or VPN.
Do not forward it from an internet router. The installer uses port 5051 by default because it is less
likely to collide with common web services than 5000, 8000 or 8080, and accepts an explicit
`--port`/`-Port` override. Port 8000 remains the internal container port.

## Windows: one command

```powershell
git clone https://github.com/omkar-motaghare/TargetHub.git
cd TargetHub
git checkout develop
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

The installer requests UAC elevation and then:

1. Installs Docker Desktop if absent.
2. Starts Docker and verifies Compose v2.
3. Detects the active IPv4 address.
4. Generates `.env` with random secrets and restricted ACLs.
5. Builds and starts TargetHub and PostgreSQL.
6. Verifies `/health/live` and `/health/ready`.
7. Creates a Windows Defender Firewall rule for Private/Domain profiles.
8. Registers `TargetHub Server Startup` for automatic restart after user logon.

If WSL or Docker requires a reboot, reboot and run the same command again. Do not use `-Force`; the installer will reuse the existing secrets and data.

## Linux: one command

```bash
git clone https://github.com/omkar-motaghare/TargetHub.git
cd TargetHub
git checkout develop
sudo ./scripts/install.sh
```

The installer detects the supported APT distribution, installs Docker Engine/Compose and host prerequisites when absent, enables Docker at boot, generates mode-`0600` configuration, starts the stack and performs health checks. Containers use `restart: unless-stopped` so they return after reboot.

## Installer options

| Linux | Windows | Purpose |
| --- | --- | --- |
| `--port 8080` | `-Port 8080` | Change published port |
| `--project team_a` | `-Project team_a` | Change Compose project name |
| `--bind 192.168.3.100` | `-Bind 192.168.3.100` | Limit publication to one host interface |
| `--domain hub.example.com` | `-Domain hub.example.com` | Publish Caddy HTTPS on 80/443 |
| `--url http://lab-server:5051` | `-Url http://lab-server:5051` | Override detected public address |
| `--image <ref>` | `-Image <ref>` | Pull an approved image instead of building source |
| `--skip-deps` | `-SkipDependencyInstall` | For IT-managed hosts only |
| `--no-start` | `-NoStart` | Prepare dependencies/configuration without starting |
| `--force` | `-Force` | Rotate all secrets; use only intentionally |

## First login

1. Open the URL printed by the installer, ending in `/app`.
2. Enter the bootstrap token printed by the installer.
3. Create the first administrator.
4. Store `.env` securely and never paste it into chat, email or tickets.

The bootstrap endpoint refuses additional setup after the first user exists.

## Validate

```bash
docker compose ps
curl http://<server-ip>:5051/health/live
curl http://<server-ip>:5051/health/ready
```

Both `targethub-api-1` and `targethub-db-1` should be healthy.

## Install an agent

1. Go to **Admin → Agents**.
2. Create a one-time enrollment for Linux/Raspberry Pi or Windows.
3. Run the generated command on the agent host with administrative privileges.
4. The Windows agent installer installs Python 3.12 and `pyserial` automatically when Python 3.10+ is absent.
5. Wait for the agent to appear online and report resources.

An agent is not needed for reservation-only targets or server-side DD power. For IP-only access, place an
agent next to the target and configure session-bound TCP tunnels. Browser SSH/Telnet requires the
matching Agent runtime from the deployed Hub build; upgrade the Hub/database first and then
replace/reinstall the Agent while preserving its identity and config.

## Day-2 operations

```bash
docker compose ps
docker compose logs -f api
docker compose restart
scripts/backup.sh backups/
scripts/restore.sh --yes <backup-file>
```

Before upgrading, create and verify a backup. Pull the approved commit/release and rerun the platform installer. See [Upgrade and rollback](../operations/upgrade.md) and [Backup and restore](../deployment/backup.md).

## HTTPS

Use `--domain`/`-Domain` only when the hostname has public DNS and ACME can reach ports 80/443. The
installer enables the Caddy overlay, writes the HTTPS `TARGETHUB_PUBLIC_URL`, and stops publishing the
API port directly. For a trusted closed lab without public DNS, keep the default HTTP URL and bind it to
the lab interface; do not forward it from an internet router.

## Known limitations

- Windows automatic server startup currently uses Docker Desktop plus a logon-triggered scheduled task; pre-logon behavior still needs qualification.
- Source builds are currently the default. Internal published images are the intended production distribution.
- HTTP traffic is unencrypted. Use only on trusted internal networks; use the documented reverse-proxy/TLS path when required.
- Automated backup scheduling, `targethub doctor` and fully orchestrated rollback remain planned production-hardening work.