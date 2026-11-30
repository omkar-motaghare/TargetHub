# Raspberry Pi as a TargetHub agent

A Raspberry Pi 4 or 5 is a suitable always-on lab agent for USB-serial adapters, relay boards, flashing probes and network gateways. It connects outbound to TargetHub; no inbound agent port is required.

## Supported baseline

- Raspberry Pi OS Bookworm 64-bit or Debian 12/Ubuntu with `systemd`.
- Python 3.9+.
- Stable hostname and DHCP reservation/static IP.
- Synchronized time (`timedatectl`).
- Prefer wired Ethernet and a powered USB hub for permanent installations.

Validated host inventory to date: Raspberry Pi 4 Model B Rev 1.2, Debian 12 Bookworm, ARM64, Linux 6.6, Python 3.11, synchronized NTP, working outbound DNS/HTTP(S), `gpiochip0`, and membership in `dialout`, `gpio` and `plugdev`. Agent enrollment and physical-board validation remain pending.

## Prepare

```bash
sudo apt update
sudo apt install -y python3 curl gpiod usbutils
hostname -I
timedatectl
gpioinfo
```

## Enroll

In TargetHub, open **Admin → Agents**, create a Linux enrollment and run the generated command on the Pi. The installer creates a `targethub` system user, installs the agent under `/opt/targethub-agent`, writes protected configuration under `/etc/targethub-agent`, and enables `targethub-agent@<instance>.service`.

```bash
systemctl status 'targethub-agent@*'
sudo journalctl -u 'targethub-agent@*' -n 100 --no-pager
```

## Serial

Use stable paths under `/dev/serial/by-id/` instead of `/dev/ttyUSB0` or `/dev/ttyACM0` when possible.

```bash
ls -la /dev/serial/by-id
lsusb
sudo dmesg | tail -n 50
```

The onboard UART may be occupied by the Linux serial console. Do not assign `/dev/serial0` until the login console is disabled and the required UART is confirmed.

## GPIO relays

```bash
gpioinfo
```

- Pi 4 and earlier normally expose header GPIO through `gpiochip0`.
- Pi 5 commonly uses `gpiochip4`; always confirm with `gpioinfo`.
- Use the `gpiod` backend on current kernels.
- Confirm active-high/active-low behavior before switching a relay.
- Never power a target directly from a GPIO pin; use a relay board or transistor/driver stage.

## Hardware qualification sequence

1. Enroll agent and verify heartbeat.
2. Stop agent and confirm offline detection in about 45 seconds.
3. Reboot Pi and verify automatic recovery.
4. Connect one USB serial target and map its stable resource.
5. Verify browser serial input/output, buffering and transcript download.
6. Add one relay and verify status/on/off/cycle safely.
7. Add one flashing tool and verify checksum-enforced deployment.
8. Unplug/replug devices and verify predictable recovery.

See the [agent guide](agent-guide.md) and [manual verification checklist](../MANUAL_VERIFICATION_CHECKLIST.md).