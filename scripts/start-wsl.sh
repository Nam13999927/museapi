#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export MUSE2API_HOME="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
export MUSE2API_HOST="${MUSE2API_HOST:-127.0.0.1}"
export MUSE2API_PORT="${MUSE2API_PORT:-18610}"
VENV="${MUSEAPI_VENV:-$MUSE2API_HOME/venv}"
if [ ! -x "$VENV/bin/python" ] && [ -x "$HOME/.cache/museapi/.venv/bin/python" ]; then
  VENV="$HOME/.cache/museapi/.venv"
fi

if [ ! -x "$VENV/bin/python" ]; then
  echo "Missing Linux/WSL2 virtualenv at $VENV" >&2
  exit 1
fi

mkdir -p "$MUSE2API_HOME/data/media" "$MUSE2API_HOME/data/downloads"

ENV_FILE="$MUSE2API_HOME/.env"
if [ ! -f "$ENV_FILE" ]; then
  GEN_KEY="$("$VENV/bin/python" -c 'import secrets; print("sk-muse-" + secrets.token_hex(16))')"
  umask 077
  cat > "$ENV_FILE" <<EOF
MUSE2API_KEY=$GEN_KEY
MUSE2API_HOST=$MUSE2API_HOST
MUSE2API_PORT=$MUSE2API_PORT
EOF
  chmod 600 "$ENV_FILE"
  echo "Generated API key in $ENV_FILE"
fi

cd "$REPO_DIR"
exec "$VENV/bin/python" -m uvicorn app:app --host "$MUSE2API_HOST" --port "$MUSE2API_PORT"
