#!/usr/bin/env bash
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VENV="${MUSEAPI_VENV:-$HOME/.local/share/museapi/venv}"
if [ ! -x "$VENV/bin/pytest" ] && [ -x "$HOME/.cache/museapi/.venv/bin/pytest" ]; then
  VENV="$HOME/.cache/museapi/.venv"
fi
TMP_HOME="$(mktemp -d /tmp/museapi-test-XXXXXX)"
trap 'rm -rf "$TMP_HOME"' EXIT

export MUSE2API_HOME="$TMP_HOME"
export MUSE2API_PROFILE_ROOT="$TMP_HOME/profiles"
export MUSE2API_AUTO_UPDATE=0

cd "$REPO_DIR"
PYTHONPATH="$REPO_DIR" "$VENV/bin/pytest" \
  tests/test_museapi_config.py \
  tests/test_tool_bridge.py \
  tests/test_thread_state.py \
  tests/test_protocol_adapters.py \
  tests/test_engine_capture.py \
  tests/test_gateway_integration.py \
  tests/test_anthropic_messages.py \
  tests/test_local_isolation.py \
  tests/test_auto_login.py \
  tests/test_hardening.py \
  tests/test_win_tray.py \
  tests/test_public_safe.py \
  -v "$@"
