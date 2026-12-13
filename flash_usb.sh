#!/bin/zsh
set -euo pipefail

cd "$(dirname "$0")"
FW_VER=$(sed -n 's/^#define FIRMWARE_VERSION "\(.*\)"/\1/p' src/config.h | head -n 1)
echo "正在通过 USB 烧录 SmartDeskDisplay ${FW_VER:-unknown}..."
python3 -m platformio run --target upload

echo "烧录完成，正在打开串口日志。按 Ctrl+C 退出监视器。"
exec python3 -m platformio device monitor --baud 115200
