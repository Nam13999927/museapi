#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
export MUSE2API_HOME="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
export MUSE2API_PROFILE_ROOT="${MUSE2API_PROFILE_ROOT:-$MUSE2API_HOME/profiles}"
export MUSE2API_AUTO_UPDATE="${MUSE2API_AUTO_UPDATE:-0}"

VENV="${MUSEAPI_VENV:-$MUSE2API_HOME/venv}"
if [ ! -x "$VENV/bin/python" ] && [ -x "$HOME/.cache/museapi/.venv/bin/python" ]; then
  VENV="$HOME/.cache/museapi/.venv"
fi

if [ ! -x "$VENV/bin/python" ]; then
  echo "[!] Virtualenv not found at $VENV." >&2
  echo "    Run Install-macOS.command (macOS) or bash scripts/install-linux.sh (Linux/WSL2) first." >&2
  exit 1
fi

HOST="${MUSE2API_HOST:-127.0.0.1}"
PORT="${MUSE2API_PORT:-}"
ENV_FILE="$MUSE2API_HOME/.env"

read_env_val() {
  local key="$1"
  if [ -f "$ENV_FILE" ]; then
    "$VENV/bin/python" - "$ENV_FILE" "$key" <<'PY'
import sys
p, k = sys.argv[1], sys.argv[2]
try:
    for line in open(p, encoding="utf-8-sig", errors="ignore"):
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        ek, ev = s.split("=", 1)
        if ek.strip().lstrip("\ufeff") == k:
            print(ev.strip().strip("'\""))
            break
except OSError:
    pass
PY
  fi
}

if [ -z "$PORT" ]; then
  PORT="$(read_env_val MUSE2API_PORT)"
fi
PORT="${PORT:-18610}"

open_admin_browser() {
  local key browser_host url
  key="$(read_env_val MUSE2API_KEY)"
  browser_host="$HOST"
  if [ "$browser_host" = "0.0.0.0" ] || [ -z "$browser_host" ]; then
    browser_host="127.0.0.1"
  fi
  url="$("$VENV/bin/python" - "$browser_host" "$PORT" "$key" <<'PY'
import sys
from urllib.parse import quote
h, p, k = sys.argv[1], sys.argv[2], sys.argv[3].strip()
print(f"http://{h}:{p}/#key={quote(k, safe='')}" if k else f"http://{h}:{p}/")
PY
)"
  if command -v open >/dev/null 2>&1; then
    open "$url" >/dev/null 2>&1 || true
  elif command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$url" >/dev/null 2>&1 || true
  else
    echo "[*] Open in your browser: http://${browser_host}:${PORT}/"
  fi
}

is_healthy() {
  local check_host="$HOST"
  if [ "$check_host" = "0.0.0.0" ] || [ -z "$check_host" ]; then
    check_host="127.0.0.1"
  fi
  "$VENV/bin/python" - "http://${check_host}:${PORT}/healthz" <<'PY' >/dev/null 2>&1
import sys, urllib.request
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
with opener.open(sys.argv[1], timeout=1.5) as r:
    sys.exit(0 if r.status == 200 else 1)
PY
}

if is_healthy; then
  echo "[*] MuseAPI is already running at http://${HOST}:${PORT}/"
  open_admin_browser
  exit 0
fi

mkdir -p "$MUSE2API_HOME/data/media" "$MUSE2API_HOME/data/downloads" "$MUSE2API_HOME/logs" "$MUSE2API_PROFILE_ROOT"
LOG_FILE="$MUSE2API_HOME/logs/museapi.log"

cd "$REPO_DIR"
"$VENV/bin/python" -m uvicorn app:app --host "$HOST" --port "$PORT" >> "$LOG_FILE" 2>&1 &
SERVER_PID=$!

cleanup() {
  if kill -0 "$SERVER_PID" >/dev/null 2>&1; then
    kill "$SERVER_PID" >/dev/null 2>&1 || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup INT TERM

echo "[*] Starting MuseAPI at http://${HOST}:${PORT}/ ..."
for _ in $(seq 1 50); do
  if ! kill -0 "$SERVER_PID" >/dev/null 2>&1; then
    echo "[!] MuseAPI exited unexpectedly. Last log lines:" >&2
    tail -n 25 "$LOG_FILE" >&2 || true
    exit 1
  fi
  if is_healthy; then
    echo "[+] MuseAPI is running! Runtime data: $MUSE2API_HOME"
    echo "[*] Press Ctrl+C in this window to stop MuseAPI."
    open_admin_browser
    wait "$SERVER_PID"
    exit $?
  fi
  sleep 0.5
done

echo "[!] Timed out waiting for MuseAPI. Check log: $LOG_FILE" >&2
cleanup
exit 1
