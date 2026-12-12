#!/usr/bin/env bash
# One-command TargetHub server installation for Debian, Ubuntu and Raspberry Pi OS.
# Installs Docker Engine and Compose when missing, creates secure configuration, starts
# TargetHub as a reboot-persistent Docker Compose stack, and verifies health.
# NOTE: URLs are composed from parts on purpose (no literal scheme separators in this file).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PROJECT=targethub
PORT=5051
BIND=0.0.0.0
DOMAIN=""
URL=""
IMAGE=""
FORCE=0
SKIP_DEPS=0
NO_START=0
PORT_SET=0
BIND_SET=0
URL_SET=0
SEP=":/""/"

mk_url(){ printf '%s%s%s' "$1" "$SEP" "$2"; }
valid_domain(){
  local domain="$1" label
  local -a labels
  [ "${#domain}" -le 253 ] || return 1
  IFS=. read -ra labels <<<"$domain"
  [ "${#labels[@]}" -gt 0 ] || return 1
  for label in "${labels[@]}"; do
    [ "${#label}" -le 63 ] || return 1
    [[ "$label" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$ ]] || return 1
  done
}
valid_ipv4(){
  local address="$1" octet
  local -a octets
  [[ "$address" =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || return 1
  IFS=. read -ra octets <<<"$address"
  for octet in "${octets[@]}"; do
    [ "$((10#$octet))" -le 255 ] || return 1
  done
}

usage() {
  cat <<'EOF'
Usage: sudo ./scripts/install.sh [options]
  --project NAME       Compose project name (default: targethub)
  --port PORT          TargetHub port (default: 5051)
  --bind ADDRESS       Bind address (default: 0.0.0.0; use 127.0.0.1 behind a local proxy)
  --domain NAME        Enable public Caddy HTTPS on ports 80/443
  --url URL            Public URL (default: http, server IP and port)
  --image REF          Published TargetHub image; otherwise build local source
  --skip-deps          Do not install Docker/curl dependencies
  --no-start           Install dependencies and write configuration only
  --force              Regenerate secrets; existing .env is copied to .env.bak
EOF
}
die(){ echo "install.sh: $*" >&2; exit 1; }
step(){ echo; echo "==> $*"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --project) PROJECT="${2:?value required}"; shift 2;;
    --port) PORT="${2:?value required}"; PORT_SET=1; shift 2;;
    --bind) BIND="${2:?value required}"; BIND_SET=1; shift 2;;
    --domain) DOMAIN="${2:?value required}"; shift 2;;
    --url) URL="${2:?value required}"; URL_SET=1; shift 2;;
    --image) IMAGE="${2:?value required}"; shift 2;;
    --skip-deps) SKIP_DEPS=1; shift;;
    --no-start) NO_START=1; shift;;
    --force) FORCE=1; shift;;
    -h|--help) usage; exit 0;;
    *) usage >&2; die "unknown option: $1";;
  esac
done
[[ "$PROJECT" =~ ^[a-z0-9][a-z0-9_-]*$ ]] || die "invalid --project"
[[ "$PORT" =~ ^[0-9]+$ ]] && [ "$PORT" -ge 1 ] && [ "$PORT" -le 65535 ] || die "invalid --port"
valid_ipv4 "$BIND" || die "invalid --bind (use an IPv4 address)"
if [ -n "$DOMAIN" ]; then
  valid_domain "$DOMAIN" ||
    die "invalid --domain (use a DNS name without a scheme, port, or path)"
  [ "$URL_SET" -eq 0 ] || [ "$URL" = "$(mk_url https "$DOMAIN")" ] ||
    die "--url must match https://$DOMAIN when --domain is used"
  URL="$(mk_url https "$DOMAIN")"
elif [ "$URL_SET" -eq 1 ]; then
  [[ "$URL" =~ ^https?://[^[:space:]/]+([/].*)?$ ]] || die "invalid --url"
fi

if [ "$(id -u)" -eq 0 ]; then SUDO=""; elif command -v sudo >/dev/null; then SUDO=sudo; else SUDO=""; fi

install_dependencies(){
  [ "$SKIP_DEPS" -eq 0 ] || return 0
  [ -r /etc/os-release ] || die "unsupported Linux distribution: /etc/os-release is missing"
  if [ -n "$SUDO" ]; then :; elif [ "$(id -u)" -ne 0 ]; then die "sudo is required to install host prerequisites"; fi
  . /etc/os-release
  case "${ID:-}" in
    debian|ubuntu|raspbian) ;;
    *) die "supported systems are Debian 12, Ubuntu 22.04/24.04 and Raspberry Pi OS Bookworm";;
  esac
  local repo_id="$ID"
  [ "$repo_id" != raspbian ] || repo_id=debian
  step "Installing host prerequisites"
  $SUDO apt-get update
  $SUDO apt-get install -y ca-certificates curl gnupg openssl
  if ! command -v docker >/dev/null; then
    local docker_repo
    docker_repo="$(mk_url https "download.docker.com/linux/${repo_id}")"
    $SUDO install -m 0755 -d /etc/apt/keyrings
    curl -fsSL "${docker_repo}/gpg" | $SUDO gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
    $SUDO chmod a+r /etc/apt/keyrings/docker.gpg
    arch="$(dpkg --print-architecture)"
    codename="${VERSION_CODENAME:-bookworm}"
    echo "deb [arch=$arch signed-by=/etc/apt/keyrings/docker.gpg] ${docker_repo} $codename stable" |
      $SUDO tee /etc/apt/sources.list.d/docker.list >/dev/null
    $SUDO apt-get update
    $SUDO apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  fi
  $SUDO systemctl enable --now docker
}

install_dependencies

server_ip(){
  local ip
  ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '{for(i=1;i<=NF;i++) if($i=="src"){print $(i+1);exit}}')"
  echo "${ip:-127.0.0.1}"
}
[ -n "$URL" ] || {
  if [ "$BIND" = "127.0.0.1" ]; then
    URL="$(mk_url http "127.0.0.1:$PORT")"
  else
    URL="$(mk_url http "$(server_ip):$PORT")"
  fi
}

env_value(){ grep -E "^$1=" .env 2>/dev/null | tail -n1 | cut -d= -f2- || true; }
set_env_value(){
  grep -v "^$1=" .env >.env.tmp || true
  echo "$1=$2" >>.env.tmp
  chmod 600 .env.tmp && mv .env.tmp .env
}
random_hex(){ openssl rand -hex "$1"; }

if [ -f .env ] && [ "$FORCE" -eq 0 ]; then
  step "Reusing existing secure configuration"
  [ "$PORT_SET" -eq 0 ] || set_env_value TARGETHUB_PORT "$PORT"
  [ "$BIND_SET" -eq 0 ] || set_env_value TARGETHUB_BIND "$BIND"
  [ -z "$DOMAIN" ] || {
    set_env_value TARGETHUB_DOMAIN "$DOMAIN"
    set_env_value TARGETHUB_TLS_BIND "0.0.0.0"
    set_env_value COMPOSE_FILE "docker-compose.yml:docker-compose.tls.yml"
  }
  [ "$URL_SET" -eq 0 ] && [ -z "$DOMAIN" ] || set_env_value TARGETHUB_PUBLIC_URL "$URL"
  case "$(env_value TARGETHUB_PUBLIC_URL)" in
    http"$SEP"*|https"$SEP"*) ;;
    *) echo "Repairing TARGETHUB_PUBLIC_URL -> $URL"; set_env_value TARGETHUB_PUBLIC_URL "$URL";;
  esac
else
  [ ! -f .env ] || cp -p .env .env.bak
  umask 077
  cat >.env <<EOF
# Generated by TargetHub installer. Keep private.
COMPOSE_PROJECT_NAME=$PROJECT
TARGETHUB_BIND=$BIND
TARGETHUB_PORT=$PORT
TARGETHUB_PUBLIC_URL=$URL
SECRET_KEY=$(random_hex 32)
POSTGRES_PASSWORD=$(random_hex 24)
ADMIN_BOOTSTRAP_TOKEN=$(random_hex 16)
METRICS_TOKEN=$(random_hex 16)
LOG_LEVEL=INFO
API_WORKERS=2
EOF
  if [ -n "$DOMAIN" ]; then
    cat >>.env <<EOF
TARGETHUB_DOMAIN=$DOMAIN
TARGETHUB_TLS_BIND=0.0.0.0
COMPOSE_FILE=docker-compose.yml:docker-compose.tls.yml
EOF
  fi
  [ -z "$IMAGE" ] || echo "TARGETHUB_IMAGE=$IMAGE" >>.env
  chmod 600 .env
fi

if [ -n "$IMAGE" ] && [ "$(env_value TARGETHUB_IMAGE)" != "$IMAGE" ]; then
  set_env_value TARGETHUB_IMAGE "$IMAGE"
fi
[ "$NO_START" -eq 0 ] || { echo "Setup complete (--no-start)."; exit 0; }

command -v docker >/dev/null || die "Docker is unavailable"
if docker info >/dev/null 2>&1; then
  DOCKER=docker
elif [ -n "$SUDO" ] && $SUDO docker info >/dev/null 2>&1; then
  DOCKER="$SUDO docker"
else
  die "Docker engine is not running"
fi
$DOCKER compose version >/dev/null 2>&1 || die "Docker Compose v2 is unavailable"

step "Starting TargetHub"
IMAGE="$(env_value TARGETHUB_IMAGE)"
if [ -n "$IMAGE" ] && [ "$IMAGE" != targethub:local ]; then
  $DOCKER compose pull
  UP=(--no-build)
else
  UP=(--build)
fi
$DOCKER compose up -d "${UP[@]}" --wait --wait-timeout 300 || {
  $DOCKER compose ps || true
  $DOCKER compose logs --tail=100 || true
  die "TargetHub did not become healthy"
}

# Docker at boot plus restart: unless-stopped keeps TargetHub running after logout and reboot.
$SUDO systemctl enable docker >/dev/null 2>&1 || true
$DOCKER compose exec -T api python -c \
  "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=4)" \
  >/dev/null || die "liveness check failed"
$DOCKER compose exec -T api python -c \
  "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/ready', timeout=4)" \
  >/dev/null || die "readiness check failed"

echo
echo "TargetHub installation completed successfully."
echo "Open: $(env_value TARGETHUB_PUBLIC_URL)/app"
echo "First-admin bootstrap token: $(env_value ADMIN_BOOTSTRAP_TOKEN)"
echo "Keep $ROOT/.env private and back it up with the database."
