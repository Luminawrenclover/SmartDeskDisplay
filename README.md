# SmartDeskDisplay

> **ESP32-S3 开源桌面 AI 智能屏** — 3D 水豚噜噜景深表盘 · 6 套桌宠主题零重启热切 · 极简扫码配网 · 6 位激活码绑定 · 单端口统一 Web 控制台 · 多厂商大模型热切换 · 30 天排班日历（支持图片 OCR 与 Excel 直导）· PC 性能副屏 · 语音陪伴与可选 iPhone 操控

![License](https://img.shields.io/badge/license-GPL--3.0-blue.svg)
![Version](https://img.shields.io/badge/version-v0.7.6-brightgreen.svg)
![Chip](https://img.shields.io/badge/MCU-ESP32--S3-orange.svg)
![Python](https://img.shields.io/badge/python-3.9%2B-3776ab.svg)

---

## 核心特性（v0.7.6）

参考 **小智 AI (`xiaozhi-esp32`)** 的端云分离架构，并针对家庭局域网自部署场景深度优化：

- **6 套桌宠主题与 3D 景深画报时钟**：内置「水豚噜噜（暖石灰画廊）」「水豚暗橱窗（丝绒曜石）」「抹茶小青蛙」「红领巾阿柴」「复古掌机崽」「像素宇航员」，支持控制台**零重启热切换**、抗锯齿丝滑字库与 23:00 夜间休眠时钟。
- **零 `.env` 首次引导向导**：无需手写配置文件，启动服务端后浏览器打开 `http://localhost:8000`，跟随 3 步向导即可完成控制台密码、大模型、音色与城市配置。
- **极简扫码配网 + 自动发现**：ESP32 屏幕展示 Wi-Fi 二维码，手机扫码连热点**只需选 2.4GHz Wi-Fi 输密码**；连网后通过 **UDP + mDNS** 自动发现局域网服务端，路由器换 IP 也不失联。
- **小智同款 6 位激活码绑定**：设备自动请求 `/api/ota` 并在屏幕展示 **6 位激活码 + 扫码直达二维码**，控制台输入激活码一键绑定并签发独立设备令牌（告别手抄 IP 和 Token）。
- **任意 OpenAI 兼容大模型热切换**：内置 DeepSeek、智谱 GLM、阿里云百炼 (Qwen)、硅基流动、火山方舟豆包、OpenAI、OpenRouter、**本地 Ollama** 预设，支持在线「测试连接」，保存即热生效，**无需重启服务**。
- **免费语音开箱即用 + 双模式试听**：默认内置微软 EdgeTTS（18 种普通话/方言/粤语/多语言音色，零 Key 免费）；同时支持 DeepSeek 原生音色及 OpenAI/Kokoro/CosyVoice 兼容 TTS；支持**浏览器直接试听**与桌面屏实机试听。
- **多角色人设与自定义唤醒词**：内置 8 套性格预设，支持创建无限个自定义角色、JSON 导入导出分享，以及语音口头切换角色/音色。
- **排班与日程多方式导入**：支持**图片 OCR 网格切片高精度识别**、**Excel (`.xlsx`) / `.csv` 零误差直导**以及文本粘贴解析，自动同步并缓存在 ESP32 NVS 中，离线也能查看 30 天全月排班日历。
- **天气推送、PC 性能副屏与无线 HTTP OTA**：控制台搜索城市自动推送天气；内置全平台 `psutil` PC 性能监控副屏；网页上传 `.bin` 一键推送无线升级。
- **跨平台核心 & 可选插件解耦**：核心功能全平台运行（macOS / Linux / Windows / 树莓派 / NAS / Docker）；macOS 专属的 iPhone BLE + 视觉操控解耦为可选插件。

---

## 5 分钟快速上手

### 第一步：启动统一服务端（二选一）

#### 方式 A：Docker 一键启动（推荐）
```bash
docker compose up -d
```
> 如需完全免费离线的本地语音识别（Faster-Whisper），可使用：
> ```bash
> docker compose --profile local-asr up -d
> ```
> 若运行在 Linux 主机上，建议取消 `docker-compose.yml` 中 `network_mode: host` 注释，以获得完整的局域网 mDNS / UDP 自动发现体验。

#### 方式 B：Python 本地运行
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
./start.sh
```
> Windows 用户可执行 `python server\app.py`（需要已安装 `ffmpeg` 并位于 `PATH` 中，用于部分音频格式转换）。

启动后在浏览器打开 **`http://localhost:8000`**，按首次引导向导设置控制台密码、填写任意大模型 API Key（或本地 Ollama）、挑选音色与天气城市。

---

### 第二步：烧录 ESP32-S3 固件

1. 硬件物料清单（BOM）与引脚接线请查看：[docs/HARDWARE.md](docs/HARDWARE.md)。
2. 方式一（源码编译烧录）：克隆仓库后使用 PlatformIO 编译烧录：
   ```bash
   python3 -m pip install --user platformio
   python3 -m platformio run --target upload
   ```
   （macOS 也可直接运行 `./flash_usb.sh` 自动烧录并打开串口日志。）
3. 方式二（网页一键刷机）：开启本仓库 GitHub Pages（将发布目录设为 `docs/`）后，即可使用 Chrome / Edge 访问 `docs/flash/` 通过 [ESP Web Tools](docs/flash/index.html) 免环境一键烧录预编译固件。

---

### 第三步：扫码配网 & 输入 6 位激活码绑定

1. ESP32-S3 首次上电开启热点 `SmartDesk-XXXX`，屏幕左侧显示 **Wi-Fi 二维码**。
2. 手机扫码连上热点，在弹出的极简配网页选择家庭 **2.4GHz Wi-Fi** 并输入密码保存（局域网部署**无需填写服务端地址**；如部署在公网 VPS，可在「高级选项」填入域名）。
3. 重启连上 Wi-Fi 后，ESP32 自动发现局域网内的 SmartDesk Server，屏幕弹出 **6 位数字激活码** 与扫码直达二维码。
4. 手机扫码或在电脑浏览器打开控制台 **「设备与激活」**，输入 6 位激活码点击绑定——几秒内自动同步天气、日程、主题与音量配置并上线。

---

## 系统架构

```text
ESP32-S3 (瘦身端侧固件 v0.7.6)            SmartDesk Unified Server (单端口 :8000)
├── SoftAP 极简扫码配网                   ├── 统一 Web 控制台 (Onboarding/设备/主题/角色/日程/模型)
├── mDNS + UDP 局域网自动发现  ─────────▶ ├── /api/ota (6位激活码签发 + HTTP OTA 固件分发)
├── /api/ota 激活与 HTTP OTA              ├── /ws/v1/ (全双工语音流 + 天气/日程/主题/IoT 控制)
├── 屏幕 / 桌宠 / VAD / I2S / BLE ◀═════▶ ├── SQLite 热配置库 (data/smartdesk.db)
└── NVS 本地离线缓存 (日程/Token/主题)     └── 多厂商 Provider 层 (LLM / VLM / ASR / TTS)
```

---

## 项目目录结构

```text
SmartDeskDisplay/
├── src/                  # ESP32-S3 固件源码（显示、音频、VAD、配网、WebSocket、BLE）
├── boards/               # 开发板引脚配置文件（支持自定义板型，无需改 src/）
├── lib/ArduinoWebsockets # 含 ESP32-S3 握手稳定性修复的 WebSocket 库（GPL-3.0）
├── assets/               # 字体资源（Noto Sans SC）与 3D 桌宠原画精灵图
├── tools/                # 字体与桌宠精灵图 C++ 头文件生成脚本
├── server/               # 统一 Python 服务端（Web 控制台、WS 网关、OCR/Excel 排班、OTA）
│   ├── core/             # SQLite 配置存储与认证鉴权
│   ├── providers/        # 多厂商 LLM / VLM / ASR / TTS 适配层
│   ├── services/         # 天气、局域网发现、网格排班解析、OTA 分发
│   ├── static/           # Web 控制台前端页面
│   └── tests/            # 单元与端到端集成测试套件
├── docs/                 # 硬件接线指南、可选插件指南与网页一键刷机包 (docs/flash/)
├── platformio.ini        # PlatformIO 编译配置
├── Dockerfile            # 容器镜像构建定义
└── docker-compose.yml    # Docker 一键部署编排（含可选 Faster-Whisper 本地 ASR）
```

---

## 机身按键操作

| 按键动作 (`BOOT / GPIO 0`) | 效果 |
|---|---|
| **短按** | 待机态立即唤醒对话 / 播报中物理打断 / 配网与激活页跳过进入离线时钟 |
| **长按 (1.2s ~ 3.5s)** | 循环切换视图：时钟看板 → 30 天全月排班日历 → PC 硬件监控副屏 |
| **超长按 (> 3.5s)** | 强制重新进入扫码 Wi-Fi 配网模式（开机时按住 1.5s 同效） |

---

## 适配其他开发板与可选插件

- **自定义引脚 / 开发板**：参考 [boards/custom_example.h](boards/custom_example.h) 与 [docs/HARDWARE.md](docs/HARDWARE.md)，无需修改 `src/` 代码。
- **macOS iPhone 视觉操控插件**：查看 [docs/PLUGINS.md](docs/PLUGINS.md)。
- **环境变量参考**：所有配置均可在 Web 控制台完成；如需通过环境变量预设端口或兼容旧令牌，参见 [.env.example](.env.example)。

---

## 开发与测试

```bash
# 运行服务端单元与端到端集成测试
python3 -m unittest discover -s server/tests -v

# 编译验证 ESP32-S3 固件
python3 -m platformio run
```

更多贡献规范与代码提交建议请查看 [CONTRIBUTING.md](CONTRIBUTING.md)；安全部署与漏洞反馈请查看 [SECURITY.md](SECURITY.md)。

---

## 开源协议与第三方声明

- 本项目基于 **[GNU General Public License v3.0 (GPL-3.0)](LICENSE)** 开源。
- 第三方开源组件、字体许可与修改说明详见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
