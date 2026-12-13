#pragma once
#include <Arduino.h>

#define FIRMWARE_VERSION "0.7.6"

// ==================== 1. 板级引脚抽象 (boards/*.h) ====================
#ifdef BOARD_HEADER
#include BOARD_HEADER
#else
#include "../boards/devkitc_st7789_240x320.h"
#endif

// ==================== 2. 音频采样率与缓冲区配置 ====================
#define MIC_SAMPLE_RATE     16000
#define SPK_SAMPLE_RATE     22050

#define MAX_RECORD_SAMPLES  128000 // 8.0秒 @ 16kHz
#define PREROLL_SAMPLES     9600   // 0.6s @ 16kHz 环形预录缓冲

constexpr unsigned long WAKE_END_SILENCE_MS = 420;
constexpr unsigned long CHAT_END_SILENCE_MS = 560;

// ==================== 3. 零硬编码默认配置 ====================
// 所有 Wi-Fi、服务端地址、设备令牌均在配网/激活流程中动态写入 NVS，绝不编译进固件。
#ifndef DEFAULT_WIFI_SSID
#define DEFAULT_WIFI_SSID       ""
#endif

#ifndef DEFAULT_WIFI_PASS
#define DEFAULT_WIFI_PASS       ""
#endif

#ifndef DEFAULT_SERVER_URL
#define DEFAULT_SERVER_URL      ""
#endif

// 局域网 UDP 自动发现端口（需与服务端 discovery.py 一致）
#define DISCOVERY_UDP_PORT      18000

// NTP 时间同步
#define GMT_OFFSET_SEC          28800
#define DAYLIGHT_OFFSET_SEC     0
#define NTP_SERVER1             "ntp.aliyun.com"
#define NTP_SERVER2             "pool.ntp.org"
#define NTP_SERVER3             "time.apple.com"

// ==================== 4. 颜色常量 ====================
extern uint16_t C_BG;
extern uint16_t C_CARD_BG;
extern uint16_t C_CARD_BORDER;
extern uint16_t C_CARD_BORDER_HI;
extern uint16_t C_ITEM_BG;
extern uint16_t C_WHITE;
extern uint16_t C_GRAY;
extern uint16_t C_MUTED;
extern uint16_t C_CLAUDE;
extern uint16_t C_GREEN;
extern uint16_t C_YELLOW;
extern uint16_t C_CYAN;
extern uint16_t C_BLUE;
extern uint16_t C_PURPLE;
extern uint16_t C_RED;
extern uint16_t C_ORANGE;
extern uint16_t C_AMBER;
