#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
MUSE_HOME="$HOME/.local/share/museapi"
VENV_DIR="$MUSE_HOME/venv"

find_python() {
  for cand in python3 /opt/homebrew/bin/python3 /usr/local/bin/python3 /Library/Frameworks/Python.framework/Versions/Current/bin/python3; do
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
  echo "[!] Khong tim thay Python 3.10 tro len." >&2
  echo "    Tai Python tai: https://www.python.org/downloads/macos/ (hoac brew install python@3.12)" >&2
  exit 1
fi
echo "  Using Python: $SYS_PY"

BROWSER_FOUND=""
for app in \
  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge" \
  "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser" \
  "/Applications/Chromium.app/Contents/MacOS/Chromium"; do
  if [ -x "$app" ]; then
    BROWSER_FOUND="$app"
    break
  fi
done
if [ -z "$BROWSER_FOUND" ]; then
  echo "  [!] Canh bao: Khong tim thay Chrome / Edge / Brave / Chromium trong /Applications."
  echo "      Tai Google Chrome tai: https://www.google.com/chrome/"
else
  echo "  Browser found: $BROWSER_FOUND"
fi

echo "[2/4] Creating virtualenv & data directories in $MUSE_HOME..."
mkdir -p "$MUSE_HOME/data/media" "$MUSE_HOME/data/downloads" "$MUSE_HOME/logs" "$MUSE_HOME/profiles"
if [ ! -x "$VENV_DIR/bin/python" ]; then
  "$SYS_PY" -m venv "$VENV_DIR"
fi
"$VENV_DIR/bin/python" -m pip install --upgrade pip -q
"$VENV_DIR/bin/python" -m pip install -r "$REPO_DIR/requirements.txt" -q

echo "[3/4] Setting executable permissions on macOS/Unix launchers..."
chmod +x "$REPO_DIR/Install-macOS.command" "$REPO_DIR/scripts/start-macos.command" "$REPO_DIR/scripts/start-unix.sh" "$REPO_DIR/scripts/add-account.sh"

echo "[4/4] Creating Desktop launcher ~/Desktop/MuseAPI.command..."
DESKTOP_CMD="$HOME/Desktop/MuseAPI.command"
if [ -d "$HOME/Desktop" ]; then
  cat > "$DESKTOP_CMD" <<EOF
#!/usr/bin/env bash
exec "$REPO_DIR/scripts/start-macos.command"
EOF
  chmod +x "$DESKTOP_CMD"
  echo "  Created: $DESKTOP_CMD"
fi

echo ""
echo "DONE! Cai dat MuseAPI tren macOS thanh cong."
echo "  - Du lieu & API Key luu rieng tai: $MUSE_HOME"
echo "  - Bam dup 'MuseAPI.command' ngoai Desktop (hoac scripts/start-macos.command) de chay."
