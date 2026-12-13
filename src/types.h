#pragma once
#include <Arduino.h>
#include <vector>

// ==================== 1. 系统主状态机 ====================
enum SystemState {
  STATE_STANDBY_DASHBOARD,    // 极简暗黑时钟看板 (后台检测唤醒词或短按BOOT按键立刻唤醒)
  STATE_FULL_CALENDAR,        // 30天全月排班大屏日历 (全览月度排班走势)
  STATE_PC_MONITOR,           // 电脑硬件极客性能副屏 (CPU/RAM/网络上下行实时仪表)
  STATE_LISTENING_WAKE,       // 时钟后台检测到声音，正在录制语音指令/唤醒词
  STATE_THINKING_WAKE,        // 正在校验唤醒词
  STATE_XIAOZHI_LISTENING,    // 小智对话统一倾听中 (首轮或多轮连续追问，8秒窗口，实时动态声波)
  STATE_XIAOZHI_THINKING,     // 小智思考中 (调用本地网关或云端端到端极速问答)
  STATE_XIAOZHI_ACTIVE,       // 小智回答播报中 (TTS播放 + 动态声波 + 打字机字幕 + 支持物理打断)
  STATE_CONFIG_PORTAL,        // AP 软热点极简 Wi-Fi 配网模式 (Captive Portal，扫码直连配网)
  STATE_ACTIVATION,           // 小智式 6 位激活码绑定引导界面 (自动发现服务端 + 扫码激活)
  STATE_OTA_UPDATING          // 无线 HTTP OTA 固件升级进度界面
};

// 状态兼容映射
#define STATE_XIAOZHI_CONTINUOUS STATE_XIAOZHI_LISTENING
#define STATE_LISTENING_FOLLOWUP STATE_XIAOZHI_LISTENING
#define STATE_THINKING_FOLLOWUP  STATE_XIAOZHI_THINKING

// ==================== 2. UI 渲染阶段 ====================
enum XiaozhiUIPhase {
  UI_TALKING,             // 正在输出/呈现完整回答
  UI_CONTINUOUS,          // 连续对话等待中 (倒计时)
  UI_LISTENING_FOLLOWUP,  // 正在倾听追问
  UI_THINKING_FOLLOWUP    // 正在思考
};

// ==================== 3. 吉祥物情绪 ====================
enum LuluEmotion {
  EMOTE_NORMAL,   // 正常状态：自然眨眼与灵动高光
  EMOTE_HAPPY,    // 开心/说话：弯弯笑眼 (^^) + 动感嘴巴
  EMOTE_THINKING, // 思考中：环形粒子旋转眼 (Swirling AI Core)
  EMOTE_LISTENING // 倾听中：睁大好奇灵动眼 + 双层光斑
};

// ==================== 4. 数据结构 ====================
struct TodoItem {
  String text;
  bool done;
};

struct WeatherInfo {
  String city = "";
  float temp = 22.0f;
  int humidity = 68;
  int code = 0;
  String text = "晴天";
  bool valid = false;
  unsigned long lastFetchTime = 0;
};

struct BatteryInfo {
  float voltage = 4.2f;       // 实际测量电池电压 (V)
  int percentage = 100;       // 电量百分比 0 ~ 100
  bool isCharging = false;    // 是否处于充电状态
  bool isUsbPowered = true;   // 是否为 USB 供电模式 (未接分压电阻或外部插线供电)
  int adcPin = 1;             // ADC1 通道 (默认 GPIO 1)
  float dividerRatio = 2.0f;  // 分压系数 (两颗 100k 串联分压默认为 2.0)
};

struct ChatTurn {
  String user;
  String reply;
};

struct ShiftBadge {
  String label;
  uint16_t color;
};

struct DayShiftInfo {
  bool hasShift = false;
  String code = "";
  uint16_t badgeColor = 0;
  bool isChinese = false;
  bool isDone = false;
  String fullText = "";
};

struct IphoneCmd {
  String action;
  String target;
};

struct PcStats {
  int cpu = 0;             // CPU 负载百分比 0-100
  int mem = 0;             // 内存使用率 0-100
  int netDown = 0;         // 下行带宽 (KB/s)
  int netUp = 0;           // 上行带宽 (KB/s)
  int temp = 0;            // 核心温度 (℃)
  bool valid = false;
  unsigned long lastUpdateTime = 0;
};
