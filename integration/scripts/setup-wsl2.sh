#!/usr/bin/env bash
# MoneyPrinterTurbo + MSH integration-layer setup for WSL2 / Ubuntu.
# Idempotent. Does not deploy anything and does not print secrets.

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
INTEGRATION_DIR="${ROOT_DIR}/integration"
FONTS_DIR="${ROOT_DIR}/resource/fonts"
INTER_URL="https://github.com/rsms/inter/raw/master/docs/font-files/Inter-SemiBold.otf"
INTER_TTF_NAME="Inter-SemiBold.ttf"

log() { printf '[setup-wsl2] %s\n' "$*"; }
warn() { printf '[setup-wsl2] WARN: %s\n' "$*" >&2; }

require_cmd() {
  if ! command -v "$1" >/dev/null 2>&1; then
    warn "missing command: $1"
    return 1
  fi
}

install_system_packages() {
  if command -v apt-get >/dev/null 2>&1; then
    log "installing apt packages (ffmpeg, curl, python3-venv)..."
    sudo apt-get update -y
    sudo apt-get install -y --no-install-recommends \
      curl ca-certificates ffmpeg python3 python3-venv python3-pip \
      fontconfig jq
  else
    warn "apt-get not found; skipping system package install"
  fi
}

ensure_config() {
  if [[ ! -f "${ROOT_DIR}/config.toml" ]]; then
    if [[ -f "${ROOT_DIR}/config.example.toml" ]]; then
      cp "${ROOT_DIR}/config.example.toml" "${ROOT_DIR}/config.toml"
      log "created config.toml from config.example.toml (fill API keys locally)"
    else
      warn "config.example.toml missing"
    fi
  else
    log "config.toml already present"
  fi
}

ensure_env() {
  if [[ ! -f "${INTEGRATION_DIR}/.env" ]]; then
    cp "${INTEGRATION_DIR}/.env.example" "${INTEGRATION_DIR}/.env"
    log "created integration/.env from .env.example"
  else
    log "integration/.env already present"
  fi
}

install_inter_font() {
  mkdir -p "${FONTS_DIR}"
  local target="${FONTS_DIR}/${INTER_TTF_NAME}"
  if [[ -f "${target}" ]]; then
    log "Inter font already installed: ${target}"
    return 0
  fi
  log "downloading Inter SemiBold for Pearl OS preset..."
  # Inter ships OTF upstream; copy/rename for MPT font_name compatibility.
  local tmp
  tmp="$(mktemp)"
  if curl -fsSL "${INTER_URL}" -o "${tmp}"; then
    cp "${tmp}" "${target}"
    rm -f "${tmp}"
    log "installed ${target}"
  else
    rm -f "${tmp}"
    warn "failed to download Inter; Pearl OS preset will need the font manually"
  fi
}

install_python_deps() {
  if command -v uv >/dev/null 2>&1; then
    log "syncing project deps with uv..."
    (cd "${ROOT_DIR}" && uv sync --no-dev || uv sync)
  else
    log "uv not found; installing bridge requirements with pip..."
    python3 -m pip install --user -r "${INTEGRATION_DIR}/n8n_bridge/requirements.txt"
  fi
}

print_next_steps() {
  cat <<EOF

Setup complete (no deploy performed).

Next steps:
  1. Edit ${ROOT_DIR}/config.toml with your LLM / stock footage keys
  2. Edit ${INTEGRATION_DIR}/.env (set N8N_BRIDGE_SHARED_SECRET locally)
  3. Start stack:  docker compose -f ${INTEGRATION_DIR}/docker-compose.yml up --build -d
  4. Bridge health: curl http://127.0.0.1:8090/health
  5. Workers proxy: cd ${INTEGRATION_DIR}/workers/api-proxy && npm install
     (deploy only after operator approval)

Governance: branch-only work, no secrets in git, no deploys without approval.
EOF
}

main() {
  log "root=${ROOT_DIR}"
  install_system_packages
  ensure_config
  ensure_env
  install_inter_font
  install_python_deps
  print_next_steps
}

main "$@"
