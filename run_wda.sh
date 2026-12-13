#!/bin/bash
# 一键编译、自动签名并启动 iPhone WebDriverAgent (WDA) 原生操控服务
# 支持 Wi-Fi 已配对 iPhone 与 USB 连接，自动提取 WDA 局域网地址并同步给 vision_controller.py
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")" && pwd)"
WDA_DIR="$ROOT_DIR/.pio/WebDriverAgent"
export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
PYTHON_BIN="python3"
if [ -x "$ROOT_DIR/.venv/bin/python3" ]; then
  PYTHON_BIN="$ROOT_DIR/.venv/bin/python3"
fi

if [ ! -d "$DEVELOPER_DIR" ]; then
  echo "❌ 未检测到 Xcode.app，请先从 App Store 安装 Xcode。"
  exit 1
fi

# 与 Python 服务一样把 .env 当作键值数据读取，不执行其中的 shell 表达式。
# 已有环境变量优先，仅加载这个脚本需要的键。
if [ -f "$ROOT_DIR/.env" ]; then
  while IFS= read -r config_line || [ -n "$config_line" ]; do
    config_line="${config_line%$'\r'}"
    if [[ "$config_line" =~ ^[[:space:]]*([A-Za-z_][A-Za-z0-9_]*)[[:space:]]*=(.*)$ ]]; then
      config_key="${BASH_REMATCH[1]}"
      config_value="${BASH_REMATCH[2]}"
      case "$config_key" in
        WDA_UDID|WDA_TEAM_ID|WDA_LIB_BUNDLE_ID|WDA_BUNDLE_ID|GATEWAY_TOKEN|VISION_PORT)
          config_value="${config_value#"${config_value%%[![:space:]]*}"}"
          config_value="${config_value%"${config_value##*[![:space:]]}"}"
          if [[ "$config_value" == \"*\" || "$config_value" == \'*\' ]]; then
            config_value="${config_value:1:${#config_value}-2}"
          fi
          if ! declare -p "$config_key" >/dev/null 2>&1; then
            printf -v "$config_key" '%s' "$config_value"
          fi
          ;;
      esac
    fi
  done < "$ROOT_DIR/.env"
fi

# 1. 确保官方 WebDriverAgent 源码已就位
if [ ! -d "$WDA_DIR/WebDriverAgent.xcodeproj" ]; then
  echo "📦 正在克隆 Appium WebDriverAgent 到 $WDA_DIR ..."
  mkdir -p "$ROOT_DIR/.pio"
  git clone --depth 1 https://github.com/appium/WebDriverAgent.git "$WDA_DIR"
fi

if [ "${1:-}" = "--open-xcode" ]; then
  echo "🔧 正在用 Xcode 打开 WebDriverAgent 工程以完成首次 Apple ID 登录与自动签名..."
  open -a Xcode "$WDA_DIR/WebDriverAgent.xcodeproj"
  exit 0
fi

# 2. 自动探测已配对真机 UDID（优先使用 .env 中 WDA_UDID）
UDID="${WDA_UDID:-}"
if [ -z "$UDID" ]; then
  UDID="$(xcrun devicectl list devices 2>/dev/null | awk '/(^|[[:space:]])(available|connected)([[:space:]]|$)/ && !/simulated/ { for(i=1;i<=NF;i++) if($i ~ /^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{16}$|^[0-9A-Fa-f]{40}$/) { print $i; exit } }' || true)"
fi
if [ -z "$UDID" ]; then
  echo "❌ 未找到已连接的真机 iPhone。请先用 USB 线连一次 Mac 并在手机点「信任此电脑」，且在设置中开启「开发者模式」。"
  exit 1
fi

# 3. 自动探测有效的 Apple Development Team ID（优先读取 Xcode 已登录团队 OU，避免把证书括号里的个人编号当成 Team ID）
TEAM_ID="${WDA_TEAM_ID:-}"
if [ -z "$TEAM_ID" ]; then
  TEAM_ID="$(defaults read com.apple.dt.Xcode IDEProvisioningTeamManagerLastSelectedTeamID 2>/dev/null | tr -d '[:space:]' || true)"
fi
if [ -z "$TEAM_ID" ]; then
  TEAM_ID="$(security find-certificate -c "Apple Development:" -p 2>/dev/null | openssl x509 -noout -subject 2>/dev/null | sed -n 's/.*OU[[:space:]]*=[[:space:]]*\([A-Z0-9]\{10\}\).*/\1/p' | head -n 1 || true)"
fi
if [ -z "$TEAM_ID" ]; then
  echo "❌ 未找到有效的 Apple Development Team ID。请打开 Xcode -> Settings -> Accounts 登录你的 Apple ID 后重试。"
  exit 1
fi

TEAM_LOWER="$(echo "$TEAM_ID" | tr '[:upper:]' '[:lower:]')"
LIB_BUNDLE_ID="${WDA_LIB_BUNDLE_ID:-com.smartdesk.wdalib.$TEAM_LOWER}"
BUNDLE_ID="${WDA_BUNDLE_ID:-com.smartdesk.wda.$TEAM_LOWER}"

# 4. 为 WebDriverAgentLib 与 WebDriverAgentRunner 写入独立的 Bundle ID 与自动签名配置（避免命令行全局覆盖导致框架与宿主 ID 冲突）
"$PYTHON_BIN" - "$WDA_DIR/WebDriverAgent.xcodeproj/project.pbxproj" "$TEAM_ID" "$LIB_BUNDLE_ID" "$BUNDLE_ID" << 'PYEOF'
import pathlib, re, sys

pbx_path = pathlib.Path(sys.argv[1])
team_id, lib_bid, runner_bid = sys.argv[2], sys.argv[3], sys.argv[4]
text = pbx_path.read_text(encoding="utf-8")

def patch_block(block: str, old_bid: str, new_bid: str) -> str:
    block = block.replace(f"PRODUCT_BUNDLE_IDENTIFIER = {old_bid};", f"PRODUCT_BUNDLE_IDENTIFIER = {new_bid};")
    if "DEVELOPMENT_TEAM =" in block:
        block = re.sub(r'DEVELOPMENT_TEAM = [^;]*;', f'DEVELOPMENT_TEAM = {team_id};', block)
    else:
        block = block.replace(
            f"PRODUCT_BUNDLE_IDENTIFIER = {new_bid};",
            f"DEVELOPMENT_TEAM = {team_id};\n\t\t\t\tCODE_SIGN_STYLE = Automatic;\n\t\t\t\tPRODUCT_BUNDLE_IDENTIFIER = {new_bid};",
        )
    if "CODE_SIGN_STYLE =" not in block:
        block = block.replace(
            f"DEVELOPMENT_TEAM = {team_id};",
            f"CODE_SIGN_STYLE = Automatic;\n\t\t\t\tDEVELOPMENT_TEAM = {team_id};",
        )
    return block

# 仅替换 iOS 用的 WebDriverAgentLib / WebDriverAgentRunner 配置块
parts = re.split(r'(buildSettings = \{.*?\};)', text, flags=re.DOTALL)
for i, part in enumerate(parts):
    if "SDKROOT = watchos;" in part or "SDKROOT = appletvos;" in part:
        continue
    if "PRODUCT_BUNDLE_IDENTIFIER = com.facebook.WebDriverAgentLib;" in part or f"PRODUCT_BUNDLE_IDENTIFIER = {lib_bid};" in part:
        parts[i] = patch_block(part, "com.facebook.WebDriverAgentLib", lib_bid)
    elif "PRODUCT_BUNDLE_IDENTIFIER = com.facebook.WebDriverAgentRunner;" in part or f"PRODUCT_BUNDLE_IDENTIFIER = {runner_bid};" in part:
        parts[i] = patch_block(part, "com.facebook.WebDriverAgentRunner", runner_bid)

pbx_path.write_text("".join(parts), encoding="utf-8")
PYEOF

echo "================================================================"
echo " 🚀 SmartDeskDisplay - 启动 iPhone 原生 WebDriverAgent (WDA)"
echo "----------------------------------------------------------------"
echo " 目标真机 UDID:  $UDID"
echo " 签名 Team ID:   $TEAM_ID"
echo " Runner ID:      $BUNDLE_ID"
echo " Lib ID:         $LIB_BUNDLE_ID"
echo " 日志路径:       /tmp/smartdesk_wda.log"
echo "================================================================"
echo "提示：首次安装到 iPhone 时，请在手机「设置 -> 通用 -> VPN与设备管理」中信任你的开发者证书。"

# 5. 启动 xcodebuild 并在后台监听 ServerURLHere，自动同步 WDA_URL 到本机视觉服务与 .env
xcodebuild \
  -project "$WDA_DIR/WebDriverAgent.xcodeproj" \
  -scheme WebDriverAgentRunner \
  -destination "id=$UDID" \
  -allowProvisioningUpdates \
  USE_PORT=8100 \
  test 2>&1 | tee /tmp/smartdesk_wda.log | while IFS= read -r line; do
    if [[ "$line" =~ ServerURLHere-\>(http://[^<]+)\<-ServerURLHere ]]; then
      FOUND_URL="${BASH_REMATCH[1]}"
      echo ""
      echo "✅ [WDA READY] 检测到 iPhone WDA 服务已上线: $FOUND_URL"
      if [ -n "${GATEWAY_TOKEN:-}" ]; then
        CONFIG_JSON="$("$PYTHON_BIN" -c 'import json, sys; print(json.dumps({"url": sys.argv[1]}))' "$FOUND_URL")"
        if curl --fail --silent --show-error --max-time 5 -X POST "http://127.0.0.1:${VISION_PORT:-8002}/api/iphone/wda/config" \
          -H "Authorization: Bearer $GATEWAY_TOKEN" \
          -H "Content-Type: application/json" \
          -d "$CONFIG_JSON" >/dev/null; then
          echo "✅ [WDA READY] 已自动将 WDA_URL 同步至视觉控制器与 .env！"
        else
          echo "⚠️ [WDA READY] WDA 已启动，但地址同步失败。请检查视觉服务与令牌，并在控制台填入上述地址。"
        fi
      fi
    fi
  done
