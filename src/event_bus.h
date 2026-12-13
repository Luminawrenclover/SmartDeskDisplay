#pragma once
#include <Arduino.h>
#include <freertos/FreeRTOS.h>
#include <freertos/queue.h>

// 全局系统事件类型
enum SystemEventType {
  SYS_EVT_NONE = 0,
  SYS_EVT_BUTTON_SHORT_PRESS,      // BOOT 键短按
  SYS_EVT_BUTTON_LONG_PRESS,       // BOOT 键长按
  SYS_EVT_BUTTON_VERY_LONG_PRESS,  // BOOT 键超长按 (>3.5秒，触发配网)
  SYS_EVT_WAKE_DETECTED,           // VAD 待机检测到疑似唤醒语音
  SYS_EVT_SPEECH_START,            // VAD 倾听下检测到用户开始说话
  SYS_EVT_SPEECH_END,              // VAD 倾听下检测到用户说话结束
  SYS_EVT_BARGE_IN,                // 播报中用户插话打断
  SYS_EVT_TTS_SENTENCE_START,      // 网关下发单句 TTS 文本开始
  SYS_EVT_TTS_STOP,                // 网关下发 TTS 播报完成
  SYS_EVT_VIEW_SWITCH_CALENDAR,    // 请求切换到 30 天全月日历大屏
  SYS_EVT_VIEW_SWITCH_CLOCK,       // 请求切换到时钟看板
  SYS_EVT_VIEW_SWITCH_PC_MONITOR,  // 请求切换到电脑性能监控看板
  SYS_EVT_VIEW_TOGGLE_CAROUSEL,    // 切换自动轮播开关
  SYS_EVT_TASK_LIST_UPDATED,       // 待办日程列表有增删改
  SYS_EVT_VOLUME_CHANGED,          // 音量变更
  SYS_EVT_BRIGHTNESS_CHANGED,      // 背光亮度变更
  SYS_EVT_THEME_CHANGED,           // 宠物主题/夜间模式热切换
  SYS_EVT_TEST_SPEAKER,            // 异步播放喇叭测试音
  SYS_EVT_ENTER_CONFIG_PORTAL,     // 触发网页配网模式
  SYS_EVT_ENTER_ACTIVATION,        // 进入 6 位激活码绑定画面
  SYS_EVT_ACTIVATED,               // 激活成功，进入桌面看板
  SYS_EVT_OTA_REQUESTED,           // 触发无线 HTTP OTA 升级
  SYS_EVT_REBOOT                   // 远程重启设备
};

// 系统事件载荷结构体
struct SystemEvent {
  SystemEventType type;
  int32_t val;
  char text[96];
};

// 初始化系统事件总线
void initEventBus();

// 向事件总线投递事件 (线程安全)
bool postSystemEvent(SystemEventType type, int32_t val = 0, const char* str = nullptr);

// 中断服务函数中向事件总线投递事件
bool postSystemEventFromISR(SystemEventType type, int32_t val = 0, const char* str = nullptr);

// 从事件总线获取事件 (非阻塞或带等待超时)
bool getSystemEvent(SystemEvent& evt, TickType_t waitTicks = 0);
