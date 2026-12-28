#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

HOST="${POWER_HOST:-127.0.0.1}"
PORT="${POWER_PORT:-7861}"

echo "=================================================================="
echo " PowerDesk · 电力交易工作台（教学测算，未核验省级结算）"
echo " 访问地址: http://${HOST}:${PORT}"
echo " 按 Ctrl+C 停止服务"
echo "=================================================================="

if [[ -x ".venv-power/bin/powerkit" ]]; then
  exec .venv-power/bin/powerkit web "$@"
elif [[ -x ".venv-power/bin/python" ]]; then
  exec .venv-power/bin/python -m powerkit.cli web "$@"
elif command -v powerkit >/dev/null 2>&1; then
  exec powerkit web "$@"
elif [[ -x ".venv/bin/python" ]]; then
  exec .venv/bin/python -m powerkit.cli web "$@"
else
  exec python3 -m powerkit.cli web "$@"
fi
