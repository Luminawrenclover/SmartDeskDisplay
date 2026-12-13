# 参与贡献 (Contributing to SmartDeskDisplay)

感谢你关注 **SmartDeskDisplay**！欢迎提交 Bug 反馈、功能建议、开发板引脚适配与 Pull Request。

## 开发环境准备

### 1. 服务端（Python 3.9+）
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

运行全部单元测试与端到端集成测试：
```bash
python3 -m unittest discover -s server/tests -v
```

### 2. 固件端（PlatformIO / ESP32-S3）
```bash
python3 -m pip install --user platformio
python3 -m platformio run -e esp32-s3-devkitc-1
```

## 适配新开发板

如果你希望为其他 ESP32-S3 开发板或屏幕模组提供引脚支持：
1. 复制 `boards/custom_example.h` 为 `boards/<your_board>.h` 并修改引脚定义。
2. 在 `platformio.ini` 中新增对应的 `[env:<your-board>]` 环境配置。
3. 在 `docs/HARDWARE.md` 补充硬件清单与接线表。
4. 本地编译通过后提交 PR。

## 更新固件版本号与网页刷机包

修改 `src/config.h` 中的 `FIRMWARE_VERSION` 时，请同步检查：
- `server/app.py` (`SERVER_VERSION`) 与 `server/static/index.html`
- `docs/flash/manifest.json`、`docs/flash/index.html` 及对应编译产物（`firmware.bin`、`bootloader.bin`、`partitions.bin`、`boot_app0.bin`）
- `README.md` 中的版本徽章与特性说明

CI 中的 `server/tests/test_vision_controller.py` 会自动校验 `docs/flash/manifest.json` 版本号与 `src/config.h` 一致性。

## 提交规范

- 切勿提交任何密钥或本地运行数据（`.env`、`data/`、`server/persona_config.json`、`backup/` 等）。
- 请确保提交前 `python3 -m unittest discover -s server/tests -v` 与 `python3 -m platformio run` 均通过。
- PR 描述请简要说明改动目的、测试方式与硬件/平台验证情况。

## 协议说明

向本仓库提交的贡献将遵循本项目的 [GNU General Public License v3.0 (GPL-3.0)](LICENSE) 协议。
