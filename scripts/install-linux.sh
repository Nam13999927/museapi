#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MUSE_HOME="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
VENV_DIR="${MUSEAPI_VENV:-$MUSE_HOME/venv}"

find_python() {
  for cand in python3 python; do
    if command -v "$cand" >/dev/null 2>&1; then
      local py_bin
      py_bin="$(command -v "$cand")"
      if "$py_bin" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        echo "$py_bin"
        return 0
      fi
    fi
  done
  return 1
}

echo "[1/4] Checking Python (>= 3.10)..."
if ! SYS_PY="$(find_python)"; then
  echo "[!] Python 3.10+ is required (install python3 and python3-venv)." >&2
  exit 1
fi
echo "  Using Python: $SYS_PY"

echo "[2/4] Checking Chromium/Chrome..."
if command -v chromium >/dev/null 2>&1 || command -v chromium-browser >/dev/null 2>&1 || command -v google-chrome >/dev/null 2>&1 || ls "$HOME/.cache/ms-playwright"/chromium-*/chrome-linux*/chrome >/dev/null 2>&1; then
  echo "  Chromium/Chrome detected."
else
  echo "  [!] Warning: No system Chromium/Chrome detected; Playwright Chromium can be installed with:"
  echo "      $VENV_DIR/bin/python -m playwright install chromium"
fi

echo "[3/4] Creating virtualenv & data directories in $MUSE_HOME..."
mkdir -p "$MUSE_HOME/data/media" "$MUSE_HOME/data/downloads" "$MUSE_HOME/logs" "$MUSE_HOME/profiles"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$SYS_PY" -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python" -m pip install --upgrade pip -q
"$VENV_DIR/bin/python" -m pip install -r "$REPO_DIR/requirements.txt" -q

echo "[4/4] Setting executable permissions..."
chmod +x "$REPO_DIR/scripts/start-unix.sh" "$REPO_DIR/scripts/start-linux.sh" "$REPO_DIR/scripts/add-account.sh" "$REPO_DIR/scripts/museapi-ctl.sh"

echo ""
echo "DONE! MuseAPI Linux/WSL2 setup complete."
echo "  - Runtime home: $MUSE_HOME"
echo "  - Run on-demand:  bash \"$REPO_DIR/scripts/start-linux.sh\""
echo "  - Optional systemd user service: bash \"$REPO_DIR/scripts/museapi-ctl.sh\" install-service"
