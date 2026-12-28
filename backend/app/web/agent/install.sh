#!/usr/bin/env bash
set -euo pipefail

TARGETHUB_URL=""
ENROLLMENT_TOKEN=""
AGENT_SHA256=""
ALLOW_INSECURE_HTTP="0"
ALLOW_CLOCK_UNVERIFIED="0"
SERVICE_USER="targethub"
PREFIX=""
PERSISTENT_ROOT=""
INSTALL_DIR="/opt/targethub-agent"
CONFIG_DIR="/etc/targethub-agent"
UNIT_DIR="/etc/systemd/system"
UNIT_DIR_EXPLICIT="0"

usage() {
  cat >&2 <<USAGE
Usage: install.sh --targethub-url URL --enrollment-token TOKEN --agent-sha256 SHA256 [options]

Options:
  --allow-insecure-http       Permit a plain http:// TargetHub URL (lab testing only)
  --allow-clock-unverified    Continue HTTPS enrollment without observable NTP sync
  --service-user NAME         Dedicated service account (default: targethub)
  --install-dir DIR           Agent runtime directory (default: /opt/targethub-agent)
  --config-dir DIR            Writable credentials directory (default: /etc/targethub-agent)
  --unit-dir DIR              systemd unit directory (default: /etc/systemd/system)
  --prefix DIR                Stage under DIR without account or service changes
  --persistent-root DIR       Stage a read-only-root/NFS payload at DIR and generate
                              an activation script instead of changing systemd
USAGE
}

require_value() {
  if [[ $# -lt 2 || -z "$2" ]]; then
    echo "Option $1 requires a value." >&2
    usage
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --targethub-url) require_value "$@"; TARGETHUB_URL="$2"; shift 2 ;;
    --enrollment-token) require_value "$@"; ENROLLMENT_TOKEN="$2"; shift 2 ;;
    --agent-sha256) require_value "$@"; AGENT_SHA256="$2"; shift 2 ;;
    --allow-insecure-http) ALLOW_INSECURE_HTTP="1"; shift ;;
    --allow-clock-unverified) ALLOW_CLOCK_UNVERIFIED="1"; shift ;;
    --service-user) require_value "$@"; SERVICE_USER="$2"; shift 2 ;;
    --install-dir) require_value "$@"; INSTALL_DIR="$2"; shift 2 ;;
    --config-dir) require_value "$@"; CONFIG_DIR="$2"; shift 2 ;;
    --unit-dir) require_value "$@"; UNIT_DIR="$2"; UNIT_DIR_EXPLICIT="1"; shift 2 ;;
    --prefix)
      require_value "$@"
      if [[ "$2" == "/" ]]; then
        echo "--prefix / would target the live root; omit --prefix for a live installation." >&2
        exit 2
      fi
      PREFIX="${2%/}"
      shift 2
      ;;
    --persistent-root)
      require_value "$@"
      if [[ "$2" == "/" ]]; then
        echo "--persistent-root cannot be the live root filesystem." >&2
        exit 2
      fi
      PERSISTENT_ROOT="${2%/}"
      INSTALL_DIR="$PERSISTENT_ROOT/opt/targethub-agent"
      CONFIG_DIR="$PERSISTENT_ROOT/etc/targethub-agent"
      UNIT_DIR="$PERSISTENT_ROOT/systemd/system"
      UNIT_DIR_EXPLICIT="1"
      shift 2
      ;;
    *) echo "Unknown argument: $1" >&2; usage; exit 2 ;;
  esac
done

if [[ -z "$TARGETHUB_URL" || -z "$ENROLLMENT_TOKEN" || -z "$AGENT_SHA256" ]]; then
  usage
  exit 2
fi

if [[ ! "$AGENT_SHA256" =~ ^[0-9a-fA-F]{64}$ ]]; then
  echo "--agent-sha256 must be a 64-character hex digest." >&2
  exit 2
fi

require_safe_absolute_path() {
  local label="$1"
  local path="$2"
  if [[ "$path" != /* || "$path" == *[[:space:]]* || "$path" == *%* ]]; then
    echo "$label must be an absolute path without whitespace or systemd '%' specifiers." >&2
    exit 2
  fi
}

require_safe_absolute_path "--install-dir" "$INSTALL_DIR"
require_safe_absolute_path "--config-dir" "$CONFIG_DIR"
require_safe_absolute_path "--unit-dir" "$UNIT_DIR"
if [[ -n "$PREFIX" ]]; then
  require_safe_absolute_path "--prefix" "$PREFIX"
fi
if [[ -n "$PERSISTENT_ROOT" ]]; then
  require_safe_absolute_path "--persistent-root" "$PERSISTENT_ROOT"
fi
if [[ "$SERVICE_USER" == *[[:space:]]* || "$SERVICE_USER" == *:* || "$SERVICE_USER" == */* ]]; then
  echo "--service-user contains unsupported characters." >&2
  exit 2
fi

case "$TARGETHUB_URL" in
  https://*) HTTPS_ENROLLMENT="1" ;;
  http://*)
    HTTPS_ENROLLMENT="0"
    if [[ "$ALLOW_INSECURE_HTTP" != "1" ]]; then
      echo "Refusing plain http:// TargetHub URL; use https:// or pass --allow-insecure-http." >&2
      exit 2
    fi
    ;;
  *) echo "--targethub-url must start with https:// (or http:// with --allow-insecure-http)." >&2; exit 2 ;;
esac

STAGE_ONLY="0"
if [[ -n "$PREFIX" || -n "$PERSISTENT_ROOT" || "$UNIT_DIR_EXPLICIT" == "1" && "$UNIT_DIR" != "/etc/systemd/system" ]]; then
  STAGE_ONLY="1"
fi

REQUIRED_TOOLS=(python3 sha256sum uname id mkdir dirname chmod mv rm cut grep cat date)
for tool in "${REQUIRED_TOOLS[@]}"; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "$tool is required (install the corresponding BusyBox/Yocto applet)." >&2
    exit 1
  fi
done

if [[ "$STAGE_ONLY" == "0" && "$(id -u)" -ne 0 ]]; then
  echo "Please run the installer with sudo." >&2
  exit 1
fi

if [[ "$(uname -s)" != "Linux" ]]; then
  echo "TargetHub Agent requires a Linux-based machine." >&2
  exit 1
fi

if [[ "$STAGE_ONLY" == "0" ]]; then
  for tool in systemctl chown; do
    if ! command -v "$tool" >/dev/null 2>&1; then
      echo "$tool is required for a live installation." >&2
      exit 1
    fi
  done
  if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    if ! command -v useradd >/dev/null 2>&1 && ! command -v adduser >/dev/null 2>&1; then
      echo "useradd or adduser is required to create the service account." >&2
      exit 1
    fi
  fi
fi

preflight_clock() {
  local epoch
  if ! epoch="$(date +%s 2>/dev/null)" || [[ ! "$epoch" =~ ^[0-9]+$ ]] || (( epoch < 1704067200 )); then
    echo "System clock is invalid for HTTPS/TLS. Synchronize NTP before enrollment." >&2
    exit 1
  fi
  if [[ "$ALLOW_CLOCK_UNVERIFIED" == "1" ]]; then
    echo "WARNING: continuing HTTPS enrollment without observable NTP synchronization." >&2
    return
  fi
  if command -v timedatectl >/dev/null 2>&1 \
    && [[ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)" == "yes" ]]; then
    return
  fi
  if [[ -f /run/systemd/timesync/synchronized ]]; then
    return
  fi
  if command -v chronyc >/dev/null 2>&1 \
    && chronyc tracking 2>/dev/null | grep -qE '^Leap status[[:space:]]*:[[:space:]]*Normal'; then
    return
  fi
  echo "NTP synchronization could not be verified. Enable systemd-timesyncd/chrony and retry," >&2
  echo "or use --allow-clock-unverified only after independently checking the UTC clock." >&2
  exit 1
}

if [[ "$HTTPS_ENROLLMENT" == "1" ]]; then
  preflight_clock
fi

if ! command -v curl >/dev/null 2>&1 \
  && ! command -v wget >/dev/null 2>&1; then
  echo "Neither curl nor wget is installed; using Python's HTTPS downloader." >&2
fi

download() {
  if command -v curl >/dev/null 2>&1; then
    curl -fsSL "$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then
    wget -q -O "$2" "$1"
  else
    python3 -c "import sys,urllib.request; urllib.request.urlretrieve(sys.argv[1], sys.argv[2])" "$1" "$2"
  fi
}

stage_path() {
  printf '%s%s' "$PREFIX" "$1"
}

BASE_DIR="$(stage_path "$INSTALL_DIR")"
CONFIG_ROOT="$(stage_path "$CONFIG_DIR")"
UNIT_ROOT="$(stage_path "$UNIT_DIR")"
UNIT_NAME="targethub-agent@.service"
UNIT_FILE="$UNIT_ROOT/$UNIT_NAME"
INSTANCE="$(printf '%s' "$ENROLLMENT_TOKEN" | sha256sum | cut -c1-16)"
CONFIG_PATH="$CONFIG_ROOT/${INSTANCE}.json"
SERVICE_NAME="targethub-agent@${INSTANCE}.service"
AGENT_PATH="$BASE_DIR/targethub_agent.py"
TEMP_AGENT_PATH="$BASE_DIR/targethub_agent.py.tmp"
CREATED_CONFIG="0"

cleanup_on_error() {
  rm -f "$TEMP_AGENT_PATH"
  if [[ "$CREATED_CONFIG" == "1" ]]; then
    rm -f "$CONFIG_PATH"
  fi
}
trap cleanup_on_error ERR

mkdir -p "$BASE_DIR" "$CONFIG_ROOT" "$UNIT_ROOT"

download "${TARGETHUB_URL%/}/web/agent/targethub_agent.py" "$TEMP_AGENT_PATH"
ACTUAL_SHA256="$(sha256sum "$TEMP_AGENT_PATH" | cut -d' ' -f1)"
if [[ "${ACTUAL_SHA256,,}" != "${AGENT_SHA256,,}" ]]; then
  echo "Agent checksum mismatch (expected ${AGENT_SHA256}, got ${ACTUAL_SHA256}); aborting." >&2
  rm -f "$TEMP_AGENT_PATH"
  exit 1
fi
python3 -c "import ast,sys; ast.parse(open(sys.argv[1], encoding='utf-8').read())" "$TEMP_AGENT_PATH"
chmod 0755 "$TEMP_AGENT_PATH"
mv "$TEMP_AGENT_PATH" "$AGENT_PATH"
VENV_DIR="$BASE_DIR/venv"
if [[ ! -x "$VENV_DIR/bin/python" ]]; then
  python3 -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python" -m pip install --disable-pip-version-check --quiet \
  --upgrade pyserial==3.5 cryptography==44.0.1 paramiko==3.5.1

if [[ "$STAGE_ONLY" == "0" ]]; then
  if ! id "$SERVICE_USER" >/dev/null 2>&1; then
    if command -v useradd >/dev/null 2>&1; then
      useradd --system --home-dir "$INSTALL_DIR" --shell /usr/sbin/nologin "$SERVICE_USER"
    else
      adduser -S -D -H -h "$INSTALL_DIR" -s /sbin/nologin "$SERVICE_USER"
    fi
  fi
  for group in dialout plugdev; do
    if grep -q "^${group}:" /etc/group; then
      if command -v usermod >/dev/null 2>&1; then
        usermod -aG "$group" "$SERVICE_USER"
      else
        python3 - "$SERVICE_USER" "$group" <<'PY'
import os
import sys
from pathlib import Path

username, groupname = sys.argv[1:]
path = Path("/etc/group")
lines = path.read_text(encoding="utf-8").splitlines()
updated = False
for index, line in enumerate(lines):
    fields = line.split(":")
    if len(fields) != 4 or fields[0] != groupname:
        continue
    members = [member for member in fields[3].split(",") if member]
    if username not in members:
        members.append(username)
        fields[3] = ",".join(members)
        lines[index] = ":".join(fields)
    updated = True
    break
if not updated:
    raise SystemExit(f"group {groupname} disappeared during installation")
temporary = path.with_name(f".{path.name}.targethub.tmp")
temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
os.chmod(temporary, path.stat().st_mode & 0o777)
temporary.replace(path)
PY
      fi
    fi
  done
fi

if [[ ! -f "$CONFIG_PATH" ]] || ! grep -q '"agent_id"' "$CONFIG_PATH"; then
  (
    umask 0077
    python3 - "$CONFIG_PATH" "$TARGETHUB_URL" "$ENROLLMENT_TOKEN" "$ALLOW_INSECURE_HTTP" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
config = {
    "targethub_url": sys.argv[2].rstrip("/"),
    "enrollment_token": sys.argv[3],
    "heartbeat_interval": 15,
    "operation_poll_wait_seconds": 5,
    "request_timeout": 15,
    "allow_insecure_http": sys.argv[4] == "1",
    "resources": [],
}
path.write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
PY
  )
  CREATED_CONFIG="1"
fi
chmod 0700 "$CONFIG_ROOT"
chmod 0600 "$CONFIG_PATH"

if [[ "$STAGE_ONLY" == "0" ]]; then
  chown -R "$SERVICE_USER":"$SERVICE_USER" "$CONFIG_ROOT"
fi

cat > "$UNIT_FILE" <<UNIT
[Unit]
Description=TargetHub Agent (%i)
After=network-online.target
Wants=network-online.target

[Service]
Type=notify
NotifyAccess=main
User=$SERVICE_USER
UMask=0077
WorkingDirectory=$INSTALL_DIR
ExecStart=$INSTALL_DIR/venv/bin/python $INSTALL_DIR/targethub_agent.py --config $CONFIG_DIR/%i.json
Restart=always
RestartSec=5
WatchdogSec=120
NoNewPrivileges=true
ProtectSystem=strict
ProtectHome=true
PrivateTmp=true
ProtectKernelModules=true
ProtectKernelTunables=true
ProtectKernelLogs=true
ProtectControlGroups=true
RestrictSUIDSGID=true
LockPersonality=true
ReadWritePaths=$CONFIG_DIR
MemoryMax=128M

[Install]
WantedBy=multi-user.target
UNIT
chmod 0644 "$UNIT_FILE"

if [[ -n "$PERSISTENT_ROOT" ]]; then
  ACTIVATE_SCRIPT="$PERSISTENT_ROOT/activate-targethub-agent.sh"
  STAGED_ACTIVATE_SCRIPT="$(stage_path "$ACTIVATE_SCRIPT")"
  cat > "$STAGED_ACTIVATE_SCRIPT" <<ACTIVATE
#!/bin/sh
set -eu

if [ "\$(id -u)" -ne 0 ]; then
  echo "Run this activation script as root." >&2
  exit 1
fi
for tool in id date mkdir cp chown chmod ln grep systemctl; do
  if ! command -v "\$tool" >/dev/null 2>&1; then
    echo "\$tool is required for TargetHub Agent activation." >&2
    exit 1
  fi
done
if ! id "$SERVICE_USER" >/dev/null 2>&1; then
  echo "Service account '$SERVICE_USER' must exist in the read-only image." >&2
  exit 1
fi
if [ "$HTTPS_ENROLLMENT" = "1" ]; then
  epoch="\$(date +%s 2>/dev/null || echo 0)"
  synced=0
  if command -v timedatectl >/dev/null 2>&1 \\
    && [ "\$(timedatectl show -p NTPSynchronized --value 2>/dev/null || true)" = "yes" ]; then
    synced=1
  elif [ -f /run/systemd/timesync/synchronized ]; then
    synced=1
  elif command -v chronyc >/dev/null 2>&1 \\
    && chronyc tracking 2>/dev/null | grep -qE '^Leap status[[:space:]]*:[[:space:]]*Normal'; then
    synced=1
  fi
  if [ "\$epoch" -lt 1704067200 ] || [ "\$synced" -ne 1 ]; then
    echo "HTTPS enrollment requires a valid, NTP-synchronized clock." >&2
    exit 1
  fi
fi

mkdir -p /run/systemd/system/multi-user.target.wants
cp "$UNIT_DIR/$UNIT_NAME" /run/systemd/system/$UNIT_NAME
chown -R "$SERVICE_USER":"$SERVICE_USER" "$CONFIG_DIR"
chmod 0700 "$CONFIG_DIR"
chmod 0600 "$CONFIG_DIR/${INSTANCE}.json"
ln -sf "../$UNIT_NAME" "/run/systemd/system/multi-user.target.wants/$SERVICE_NAME"
systemctl daemon-reload
systemctl restart "$SERVICE_NAME"
ACTIVATE
  chmod 0700 "$STAGED_ACTIVATE_SCRIPT"
fi

if [[ "$STAGE_ONLY" == "0" ]]; then
  systemctl daemon-reload
  systemctl enable --now "$SERVICE_NAME"
fi
trap - ERR

echo
if [[ "$STAGE_ONLY" == "0" ]]; then
  echo "TargetHub Agent instance installed and started: $SERVICE_NAME"
  echo "Check status with: systemctl status $SERVICE_NAME"
  echo "View logs with:   journalctl -u $SERVICE_NAME -f"
elif [[ -n "$PERSISTENT_ROOT" ]]; then
  echo "Persistent-storage payload staged at $(stage_path "$PERSISTENT_ROOT")."
  echo "Run $STAGED_ACTIVATE_SCRIPT after the mount and network/NTP are ready."
else
  echo "TargetHub Agent files staged in custom directories (service not started)."
  if [[ -n "$PREFIX" ]]; then
    echo "Stage root: $PREFIX"
  fi
fi
echo "Config: $CONFIG_PATH"
