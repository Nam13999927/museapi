#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
CMD="${1:-status}"
SERVICE_NAME="museapi.service"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT_FILE="$UNIT_DIR/$SERVICE_NAME"
LOG_DIR="${MUSE2API_HOME:-$HOME/.local/share/museapi}"
LOG_FILE="$LOG_DIR/logs/museapi.log"

case "$CMD" in
  install-service)
    mkdir -p "$UNIT_DIR" "$LOG_DIR/logs"
    pkill -f "uvicorn app:app" >/dev/null 2>&1 || true
    sleep 1
    cat > "$UNIT_FILE" <<EOF
[Unit]
Description=MuseAPI Local Gateway
After=network-online.target

[Service]
Type=simple
WorkingDirectory=$REPO_DIR
ExecStart=/usr/bin/env bash "$REPO_DIR/scripts/start-wsl.sh"
Restart=always
RestartSec=3
StandardOutput=append:$LOG_FILE
StandardError=append:$LOG_FILE

[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload
    systemctl --user enable --now "$SERVICE_NAME"
    systemctl --user --no-pager status "$SERVICE_NAME" || true
    ;;
  uninstall-service)
    systemctl --user disable --now "$SERVICE_NAME" >/dev/null 2>&1 || true
    pkill -f "flock -n .*\.wsl-keeper\.lock" >/dev/null 2>&1 || true
    rm -f "$UNIT_FILE" "$LOG_DIR/.wsl-keeper.lock"
    systemctl --user daemon-reload
    echo "Uninstalled $SERVICE_NAME"
    ;;
  start|stop|restart|status)
    systemctl --user --no-pager "$CMD" "$SERVICE_NAME"
    ;;
  logs)
    tail -n "${2:-60}" "$LOG_FILE"
    ;;
  *)
    echo "Usage: $0 {install-service|uninstall-service|start|stop|restart|status|logs [N]}" >&2
    exit 1
    ;;
esac
