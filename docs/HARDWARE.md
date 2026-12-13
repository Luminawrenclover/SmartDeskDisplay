# 硬件物料清单 (BOM) 与接线指南

## 1. 推荐硬件清单 (BOM)

| 模块 | 推荐型号 | 说明 |
|---|---|---|
| 主控开发板 | **ESP32-S3-DevKitC-1 (N8R8 / 8MB Flash + PSRAM)** | 需带 PSRAM（双缓冲彩色渲染 + 语音预录缓冲） |
| 彩色屏幕 | **ST7789 2.0 寸 / 2.4 寸 IPS LCD (240×320 SPI)** | 支持 3.3V 逻辑，横屏 320×240 显示 |
| 数字麦克风 | **INMP441 I2S MEMS 麦克风** | 16kHz 采样，高信噪比 |
| 数字功放 + 喇叭 | **MAX98357A I2S 功放 + 4Ω 3W 腔体喇叭** | 支持 SD 引脚硬件静音待机，零底噪 |
| 按键 | 开发板自带 `BOOT (GPIO 0)` | 短按唤醒/打断，长按切屏，长按 3.5s 配网 |
| 电池（可选） | 3.7V 锂电池 + 100kΩ×2 分压电阻接 GPIO 1 | 未接电池时自动识别为 USB 直供电 |

---

## 2. 默认引脚接线表 (`boards/devkitc_st7789_240x320.h`)

### ST7789 显示屏 (SPI2)
| 屏幕引脚 | ESP32-S3 GPIO | 说明 |
|---|---|---|
| VCC / LED | 3.3V | 供电 |
| GND | GND | 共地 |
| SCL / SCLK | `GPIO 12` | SPI 时钟 |
| SDA / MOSI | `GPIO 11` | SPI 数据 |
| DC | `GPIO 9` | 数据/命令选择 |
| CS | `GPIO 10` | 片选 |
| RST | `GPIO 8` | 复位 |
| BLK / BL | `GPIO 7` | PWM 硬件背光调光（备用脚 GPIO 38） |

### INMP441 麦克风 (I2S_NUM_0)
| 麦克风引脚 | ESP32-S3 GPIO | 说明 |
|---|---|---|
| VDD | 3.3V | 供电 |
| GND / L/R | GND | 左声道接地 |
| SCK | `GPIO 5` | 位时钟 |
| WS | `GPIO 4` | 声道选择 |
| SD | `GPIO 6` | 数据输出 |

### MAX98357A 功放 (I2S_NUM_1)
| 功放引脚 | ESP32-S3 GPIO | 说明 |
|---|---|---|
| VIN | 5V | 建议接 5V 以获充足音量 |
| GND | GND | 共地 |
| BCLK | `GPIO 16` | 位时钟 |
| LRC | `GPIO 15` | 左右声道时钟 |
| DIN | `GPIO 17` | 音频输入 |
| SD | `GPIO 3` | 硬件静音使能（待机拉低消噪） |
| GAIN | `GPIO 18` | 增益控制 |

---

## 3. 适配你自己的开发板 / 引脚

本项目参考 `xiaozhi-esp32` 的板型分层机制，所有引脚集中定义在 `boards/` 目录：

1. 复制 [boards/custom_example.h](../boards/custom_example.h) 为 `boards/my_board.h` 并修改引脚宏定义；
2. 在 [platformio.ini](../platformio.ini) 中新增一个 `[env:my-board]`，指定：
   ```ini
   build_flags =
       -Iboards
       -DBOARD_HEADER=\"my_board.h\"
   ```
3. 运行 `python3 -m platformio run -e my-board --target upload` 即可编译烧录，无需改动 `src/` 业务代码。
