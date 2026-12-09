#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export MUSE2API_HOME="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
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
read_env_val() {
  if [ -f "$ENV_FILE" ]; then
    "$VENV/bin/python" - "$ENV_FILE" "$1" <<'PY'
import sys
for line in open(sys.argv[1], encoding="utf-8-sig", errors="ignore"):
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    if k.strip().lstrip("\ufeff") == sys.argv[2]:
        print(v.strip().strip("'\""))
        break
PY
  fi
}

export MUSE2API_HOST="${MUSE2API_HOST:-$(read_env_val MUSE2API_HOST)}"
export MUSE2API_HOST="${MUSE2API_HOST:-127.0.0.1}"
export MUSE2API_PORT="${MUSE2API_PORT:-$(read_env_val MUSE2API_PORT)}"
export MUSE2API_PORT="${MUSE2API_PORT:-18610}"

if [ ! -f "$ENV_FILE" ]; then
  GEN_KEY="$("$VENV/bin/python" -c 'import secrets; print("m2a_" + secrets.token_hex(24))')"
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
