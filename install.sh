#!/usr/bin/env bash
# Installs or updates the application, and chooses the fastest way to run the language model on this machine.
#   bash install.sh          detects the graphics card
#   bash install.sh --cpu    does not use the graphics card
#   bash install.sh --yes    accepts the changes proposed for Windows without asking
# Safe to run again: accounts, database and passwords are kept.
set -euo pipefail
cd "$(dirname "$0")"

FORCE_CPU=false; YES=false
for option in "$@"; do
  case "$option" in
    --cpu) FORCE_CPU=true ;;
    --yes) YES=true ;;
    *) sed -n '2,6p' "$0"; exit 1 ;;
  esac
done

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
note() { printf '  %s\n' "$*"; }
fail() { printf '\n\033[31m%s\033[0m\n' "$*" >&2; exit 1; }
set_env() {  # set_env NAME VALUE: replaces or adds a line of .env
  local value; value=$(printf '%s' "$2" | sed 's/[&|\\]/\\&/g')
  if grep -q "^$1=" .env; then sed -i "s|^$1=.*|$1=$value|" .env; else printf '%s=%s\n' "$1" "$2" >> .env; fi
}
get_env() { grep "^$1=" .env 2>/dev/null | tail -n 1 | cut -d= -f2- || true; }

# ---------------------------------------------------------------- what is needed
say "1/4 Checking this machine"
command -v python3 >/dev/null || fail "Python 3 is missing. Install it with: sudo apt install python3"
command -v docker >/dev/null || fail "Docker is missing. Install it first: https://docs.docker.com/engine/install/"
docker info >/dev/null 2>&1 || fail "Docker is not running, or your account may not use it. Try: sudo usermod -aG docker \$USER, then open a new terminal"
version=$(docker compose version --short 2>/dev/null | tr -d v || true)
[ -n "$version" ] || fail "Docker Compose is missing. Install the package docker-compose-plugin"
[ "$(printf '2.20\n%s\n' "$version" | sort -V | head -n 1)" = "2.20" ] || fail "Docker Compose $version is too old: 2.20 or later is needed"
IMAGE="ollama/ollama:$(grep -oP 'OLLAMA_VERSION:-\K[0-9.]+' docker-compose.yml)"
WSL=false; grep -qi microsoft /proc/version && WSL=true
note "Docker Compose $version, $($WSL && echo "Windows (WSL)" || echo Linux)"

if [ ! -f .env ]; then python3 scripts/make_env.py | sed 's/^/  /'; else note "Keeping the existing .env"; fi

# ---------------------------------------------------------------- graphics card
say "2/4 Looking for a graphics card"
windows_cards() { powershell.exe -NoProfile -Command "(Get-CimInstance Win32_VideoController).Name" 2>/dev/null </dev/null | tr -d '\r' || true; }

detect() {
  $FORCE_CPU && { echo cpu; return; }
  if nvidia-smi >/dev/null 2>&1 || /usr/lib/wsl/lib/nvidia-smi >/dev/null 2>&1; then echo nvidia; return; fi
  if $WSL; then
    # AMD cards cannot be used from WSL except a few recent ones, while Ollama for Windows supports most of them.
    # "Radeon(TM) Graphics" alone is the small one inside the processor.
    windows_cards | grep -qE 'Radeon.*(RX|PRO|VII)' && { echo windows-amd; return; }
  elif [ -e /dev/kfd ] && [ -d /dev/dri ]; then echo amd; return
  fi
  echo cpu
}

use_docker_model() {  # use_docker_model [extra compose file]
  local profiles; profiles=$(get_env COMPOSE_PROFILES | tr ',' '\n' | grep -v '^ollama$' | grep . | paste -sd, - || true)
  set_env COMPOSE_PROFILES "ollama${profiles:+,$profiles}"
  set_env COMPOSE_FILE "docker-compose.yml${1:+:$1}"
  set_env OLLAMA_HOST "http://ollama:11434"
}

use_windows_model() {
  local host="$(hostname).mshome.net" answer script
  note "Your AMD card cannot be used from WSL, but it can from Windows. The model will run in Ollama for Windows."
  note "This installs Ollama for Windows if it is missing, starts it with the card enabled, and adds a firewall rule"
  note "that lets only WSL reach it. Windows will ask for an administrator's permission for the firewall rule."
  if ! $YES; then
    read -r -p "  Continue? [Y/n] " answer </dev/tty || answer=n
    case "$answer" in [nN]*) return 1 ;; esac
  fi
  if ss -ltn 2>/dev/null | grep -q ':11434 '; then
    note "Warning: another Ollama runs inside WSL and uses the same port. The application does not need it. To stop it:"
    note "  sudo snap stop --disable ollama     or     sudo systemctl disable --now ollama"
  fi
  script=$(wslpath -w scripts/windows_gpu.ps1)
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$script" </dev/null | tr -d '\r' | sed 's/^/  /' || return 1
  for _ in $(seq 1 20); do
    if curl -fs -m 3 "http://$host:11434/api/version" >/dev/null; then
      local profiles; profiles=$(get_env COMPOSE_PROFILES | tr ',' '\n' | grep -v '^ollama$' | grep . | paste -sd, - || true)
      set_env COMPOSE_PROFILES "$profiles"
      set_env COMPOSE_FILE docker-compose.yml
      set_env OLLAMA_HOST "http://$host:11434"
      docker compose --profile ollama rm -sf ollama >/dev/null 2>&1 || true  # left by an earlier choice
      return 0
    fi
    sleep 2
  done
  note "Ollama for Windows cannot be reached from WSL."
  return 1
}

card=$(detect)
case "$card" in
  nvidia)
    note "NVIDIA card found. Checking that Docker can use it (downloads the model server the first time)"
    docker pull -q "$IMAGE" >/dev/null || fail "The model server could not be downloaded. Check the internet connection"
    if docker run --rm --gpus all --entrypoint nvidia-smi "$IMAGE" >/dev/null 2>&1; then
      use_docker_model docker/gpu-nvidia.yml; note "The model will run on the NVIDIA card"
    else
      use_docker_model
      note "Docker cannot use the card yet, so the model will run on the processor for now."
      note "Install the NVIDIA Container Toolkit, then run this script again:"
      note "https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html"
    fi ;;
  amd) use_docker_model docker/gpu-amd.yml; note "AMD card found: the model will run on it" ;;
  windows-amd)
    if use_windows_model; then note "The model will run on the AMD card, in Windows"
    else use_docker_model; note "The model will run on the processor. Run this script again to use the card."; fi ;;
  cpu) use_docker_model; note "The model will run on the processor: answers take longer" ;;
esac

# ---------------------------------------------------------------- start
say "3/4 Building and starting (several minutes the first time)"
log=$(mktemp)
if ! { docker compose build --quiet && docker compose up -d --remove-orphans --quiet-pull; } >"$log" 2>&1; then
  tail -n 30 "$log"; rm -f "$log"; fail "The installation failed. The reason is above."
fi
rm -f "$log"
port=$(get_env APP_PORT); port=${port:-8000}
for _ in $(seq 1 150); do
  [ "$(docker compose ps app --format '{{.Health}}' 2>/dev/null)" = healthy ] && break
  sleep 2
done
[ "$(docker compose ps app --format '{{.Health}}' 2>/dev/null)" = healthy ] || {
  docker compose logs --tail 25 app; fail "The application did not start. The reason is above."; }

say "4/4 Ready"
note "Open http://localhost:$port"
if curl -s "http://localhost:$port/api/settings" | grep -q '"needs_admin":true'; then
  note "Setup code, to create the administrator: $(get_env SETUP_CODE)"
fi
note "The language model is downloaded in the background if needed (about 5 GB). The administration page shows the progress."
if $WSL; then note "Keep a WSL window open while you use the application."; fi
