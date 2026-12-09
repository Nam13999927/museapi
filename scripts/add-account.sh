#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MUSE_HOME="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
ENV_FILE="$MUSE_HOME/.env"
if [ ! -f "$ENV_FILE" ] && [ -f "$REPO_DIR/.env" ]; then
  ENV_FILE="$REPO_DIR/.env"
fi

VENV="${MUSEAPI_VENV:-$MUSE_HOME/venv}"
PY_BIN="$VENV/bin/python"
if [ ! -x "$PY_BIN" ] && [ -x "$HOME/.cache/museapi/.venv/bin/python" ]; then
  PY_BIN="$HOME/.cache/museapi/.venv/bin/python"
fi
if [ ! -x "$PY_BIN" ]; then
  PY_BIN="$(command -v python3 || command -v python)"
fi

if [ ! -f "$ENV_FILE" ]; then
  echo "[!] Khong tim thay file .env tai $MUSE_HOME/.env" >&2
  echo "    Hay khoi dong MuseAPI it nhat 1 lan truoc roi chay lai." >&2
  exit 1
fi

M2A_KEY="$("$PY_BIN" - "$ENV_FILE" MUSE2API_KEY <<'PY'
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
)"
M2A_PORT="$("$PY_BIN" - "$ENV_FILE" MUSE2API_PORT <<'PY'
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
)"
M2A_PORT="${M2A_PORT:-18610}"

if [ -z "$M2A_KEY" ]; then
  echo "[!] MUSE2API_KEY trong $ENV_FILE dang trong." >&2
  exit 1
fi

read -r -p "Nhap nhan tai khoan (Enter de bo qua, vd: acc-1): " ACC_LABEL || true
export MUSE2API_KEY="$M2A_KEY"

if [ -n "${ACC_LABEL:-}" ]; then
  exec "$PY_BIN" "$REPO_DIR/tools/get_muse_cookie.py" --base "http://127.0.0.1:${M2A_PORT}" --label "$ACC_LABEL"
else
  exec "$PY_BIN" "$REPO_DIR/tools/get_muse_cookie.py" --base "http://127.0.0.1:${M2A_PORT}"
fi
