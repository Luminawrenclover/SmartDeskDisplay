#pragma once
#include <Arduino.h>

// Consumer 控制键掩码定义
#define CONSUMER_NEXT_TRACK 0x0001
#define CONSUMER_PREV_TRACK 0x0002
#define CONSUMER_STOP       0x0004
#define CONSUMER_PLAY_PAUSE 0x0008
#define CONSUMER_MUTE       0x0010
#define CONSUMER_VOLUME_UP  0x0020
#define CONSUMER_VOLUME_DN  0x0040
#define CONSUMER_HOME       0x0080
#define CONSUMER_SEARCH     0x0800
#define CONSUMER_BACK       0x2000

void initBleKeyboard();
bool isIphoneConnected();

void ble_send_key(uint8_t keycode, uint8_t modifier = 0, uint32_t press_ms = 40);
void ble_type_char(char c);
void ble_type_string(const char* str);
void ble_send_consumer(uint16_t mask, uint32_t press_ms = 40);

// 标准相对坐标鼠标 (Report ID 3)。正 X 向右，正 Y 向下。
bool ble_move_mouse(int dx, int dy, int wheel = 0);
bool ble_click_mouse(uint8_t button = 1, uint8_t click_count = 1);
bool ble_drag_mouse(int dx, int dy, uint32_t duration_ms = 500, uint8_t button = 1);
bool ble_scroll_mouse(int wheel);

bool iphoneControl(const String& action, const String& target, bool waitUntilDone = false);
void iphoneControlMouse(const String& action, int dx, int dy, int wheel = 0,
                        uint8_t button = 1, uint32_t duration_ms = 500);

// BLE 状态信息
struct BleStatus {
  bool connected;
  uint32_t connectedCount;
  bool encrypted;
  bool bonded;
  int kbSubscribed;
  int consumerSubscribed;
  int mouseSubscribed;
};

BleStatus getBleStatus();
