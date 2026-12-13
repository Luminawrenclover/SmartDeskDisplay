#!/bin/bash
# 启动 SmartDeskDisplay 统一服务端（兼容旧版启动习惯）
set -euo pipefail
ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$ROOT_DIR/start.sh"
