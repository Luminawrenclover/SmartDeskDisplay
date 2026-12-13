#!/bin/bash
# SmartDeskDisplay 统一服务端一键启动脚本（单端口 :8000，零 .env 开箱即用）
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
PYTHON_BIN="python3"
if [ -x "$ROOT_DIR/.venv/bin/python3" ]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python3"
fi
cd "$ROOT_DIR"
exec "$PYTHON_BIN" server/app.py
