#include "app_state.h"
#include "audio_manager.h"
#include <Preferences.h>
#include <esp_system.h>

// 全局运行时状态实例化
volatile SystemState currentState = STATE_STANDBY_DASHBOARD;
volatile SystemState targetStandbyState = STATE_STANDBY_DASHBOARD;
volatile unsigned long stateEnterTime = 0;
unsigned long lastClockUpdate = 0;
unsigned long wakeCooldownUntil = 0;

String luluReplyText = "我在，请问有什么可以帮你？";
String currentUserQuery = "";
String currentAiEmotion = "normal";
int typeWriterChars = 0;
int dialogueTurns = 0;
String lastAudioId = "";
String lastContextReply = "";
std::vector<ChatTurn> chatHistory;

bool pendingCalendarSwitch = false;
bool pendingClockSwitch = false;
bool pendingPcSwitch = false;
bool autoCarousel = true;
unsigned long autoCarouselPauseUntil = 0;

std::vector<TodoItem> todoList;
WeatherInfo weather;
BatteryInfo battery;
PcStats pcStats;
bool needRedraw = true;

volatile bool screenDiagMode = false;

static SemaphoreHandle_t stateMutex = NULL;
static SemaphoreHandle_t todoMutex = NULL;
static SemaphoreHandle_t telemetryMutex = NULL;
static uint32_t bootCount = 0;
static int lastResetReason = 0;
static bool bootDiagnosticsInitialized = false;

void initAppState() {
  if (!stateMutex) stateMutex = xSemaphoreCreateRecursiveMutex();
  if (!todoMutex) todoMutex = xSemaphoreCreateRecursiveMutex();
  if (!telemetryMutex) telemetryMutex = xSemaphoreCreateRecursiveMutex();
  if (bootDiagnosticsInitialized) return;

  lastResetReason = (int)esp_reset_reason();
  Preferences prefs;
  prefs.begin("boot_diag", false);
  bootCount = prefs.getUInt("count", 0) + 1;
  prefs.putUInt("count", bootCount);
  prefs.putInt("reset", lastResetReason);
  prefs.end();
  bootDiagnosticsInitialized = true;
  Serial.printf("[BOOT] Boot count: %lu, reset: %s (%d)\n",
                (unsigned long)bootCount, getResetReasonName(lastResetReason), lastResetReason);
}

uint32_t getBootCount() { return bootCount; }
int getLastResetReason() { return lastResetReason; }

const char* getResetReasonName(int reason) {
  switch (reason) {
    case ESP_RST_POWERON: return "power_on";
    case ESP_RST_EXT: return "external";
    case ESP_RST_SW: return "software";
    case ESP_RST_PANIC: return "panic";
    case ESP_RST_INT_WDT: return "interrupt_watchdog";
    case ESP_RST_TASK_WDT: return "task_watchdog";
    case ESP_RST_WDT: return "watchdog";
    case ESP_RST_DEEPSLEEP: return "deep_sleep";
    case ESP_RST_BROWNOUT: return "brownout";
    case ESP_RST_SDIO: return "sdio";
    default: return "unknown";
  }
}

static void ensureAppStateMutexes() {
  if (!stateMutex || !todoMutex || !telemetryMutex) {
    initAppState();
  }
}

bool lockTodoList(TickType_t waitTicks) {
  ensureAppStateMutexes();
  if (todoMutex) {
    return (xSemaphoreTakeRecursive(todoMutex, waitTicks) == pdTRUE);
  }
  return false;
}

void unlockTodoList() {
  if (todoMutex) {
    xSemaphoreGiveRecursive(todoMutex);
  }
}

bool getTodoListCopy(std::vector<TodoItem>& out) {
  if (!lockTodoList(pdMS_TO_TICKS(200))) return false;
  out = todoList;
  unlockTodoList();
  return true;
}

std::vector<TodoItem> getTodoListCopy() {
  std::vector<TodoItem> copy;
  getTodoListCopy(copy);
  return copy;
}

bool addTodoItemSafe(const TodoItem& item) {
  if (!lockTodoList(pdMS_TO_TICKS(200))) return false;
  todoList.push_back(item);
  unlockTodoList();
  return true;
}

bool addTodoItemsBatchSafe(const std::vector<TodoItem>& items) {
  if (!lockTodoList(pdMS_TO_TICKS(200))) return false;
  todoList.insert(todoList.end(), items.begin(), items.end());
  unlockTodoList();
  return true;
}

bool clearTodoListSafe() {
  if (!lockTodoList(pdMS_TO_TICKS(200))) return false;
  todoList.clear();
  unlockTodoList();
  return true;
}

bool toggleTodoItemSafe(size_t index, const String& expectedText) {
  ensureAppStateMutexes();
  bool ok = false;
  if (lockTodoList(pdMS_TO_TICKS(200))) {
    if (index < todoList.size() && (expectedText.length() == 0 || todoList[index].text == expectedText)) {
      todoList[index].done = !todoList[index].done;
      ok = true;
    }
    unlockTodoList();
  }
  return ok;
}

bool deleteTodoItemSafe(size_t index, const String& expectedText) {
  ensureAppStateMutexes();
  bool ok = false;
  if (lockTodoList(pdMS_TO_TICKS(200))) {
    if (index < todoList.size() && (expectedText.length() == 0 || todoList[index].text == expectedText)) {
      todoList.erase(todoList.begin() + index);
      ok = true;
    }
    unlockTodoList();
  }
  return ok;
}

size_t getTodoListCountSafe() {
  ensureAppStateMutexes();
  size_t count = 0;
  if (lockTodoList(pdMS_TO_TICKS(200))) {
    count = todoList.size();
    unlockTodoList();
  }
  return count;
}

void setTodoListSafe(const std::vector<TodoItem>& items) {
  ensureAppStateMutexes();
  if (lockTodoList(pdMS_TO_TICKS(200))) {
    todoList = items;
    unlockTodoList();
  }
}

WeatherInfo getWeatherSafe() {
  ensureAppStateMutexes();
  WeatherInfo w;
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    w = weather;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
  return w;
}

void setWeatherSafe(const WeatherInfo& w) {
  ensureAppStateMutexes();
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    weather = w;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
}

BatteryInfo getBatterySafe() {
  ensureAppStateMutexes();
  BatteryInfo b;
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    b = battery;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
  return b;
}

void setBatterySafe(const BatteryInfo& b) {
  ensureAppStateMutexes();
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    battery = b;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
}

// 与回复文字共用 stateMutex，网关可在上一句尾音播放时预送下一句。
static uint32_t sentenceStart = 0, sentenceBytes = 0;
static size_t sentenceOffset = 0;

void setLuluReplyText(const String& text, uint32_t pcmBytes) {
  ensureAppStateMutexes();
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    luluReplyText = text;
    sentenceStart = getStreamPlayedBytes();
    sentenceBytes = pcmBytes;
    sentenceOffset = 0;
    xSemaphoreGiveRecursive(stateMutex);
  }
}

void appendLuluReplyText(const String& text, uint32_t pcmBytes) {
  ensureAppStateMutexes();
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    sentenceStart = sentenceBytes ? sentenceStart + sentenceBytes : getStreamPlayedBytes();
    sentenceBytes = pcmBytes;
    sentenceOffset = luluReplyText.length();
    luluReplyText += text;
    xSemaphoreGiveRecursive(stateMutex);
  }
}

String getLuluReplyText(size_t* playingByte) {
  if (playingByte) *playingByte = 0;
  ensureAppStateMutexes();
  String copy = "";
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    copy = luluReplyText;
    if (playingByte && copy.length()) {
      int32_t elapsed = (int32_t)(getStreamPlayedBytes() - sentenceStart);
      if (!sentenceBytes || elapsed >= (int32_t)sentenceBytes) *playingByte = copy.length() - 1;
      else if (elapsed < 0) *playingByte = sentenceOffset ? sentenceOffset - 1 : 0;
      else *playingByte = sentenceOffset + uint64_t(elapsed) * (copy.length() - sentenceOffset) / sentenceBytes;
    }
    xSemaphoreGiveRecursive(stateMutex);
  }
  return copy;
}

void setAiEmotion(const String& emotion) {
  ensureAppStateMutexes();
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    currentAiEmotion = emotion;
    xSemaphoreGiveRecursive(stateMutex);
  }
}

String getAiEmotion() {
  ensureAppStateMutexes();
  String copy = "normal";
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    copy = currentAiEmotion;
    xSemaphoreGiveRecursive(stateMutex);
  }
  return copy;
}

void setCurrentUserQuery(const String& query) {
  ensureAppStateMutexes();
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    currentUserQuery = query;
    xSemaphoreGiveRecursive(stateMutex);
  }
}

String getCurrentUserQuery() {
  ensureAppStateMutexes();
  String copy = "";
  if (stateMutex && xSemaphoreTakeRecursive(stateMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    copy = currentUserQuery;
    xSemaphoreGiveRecursive(stateMutex);
  }
  return copy;
}

PcStats getPcStatsSafe() {
  ensureAppStateMutexes();
  PcStats copy;
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    copy = pcStats;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
  return copy;
}

void setPcStatsSafe(const PcStats& s) {
  ensureAppStateMutexes();
  if (telemetryMutex && xSemaphoreTakeRecursive(telemetryMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    pcStats = s;
    xSemaphoreGiveRecursive(telemetryMutex);
  }
}

const char* getSystemStateName(SystemState state) {
  switch (state) {
    case STATE_STANDBY_DASHBOARD: return "standby_dashboard";
    case STATE_FULL_CALENDAR: return "full_calendar";
    case STATE_PC_MONITOR: return "pc_monitor";
    case STATE_LISTENING_WAKE: return "listening_wake";
    case STATE_THINKING_WAKE: return "thinking_wake";
    case STATE_XIAOZHI_LISTENING: return "xiaozhi_listening";
    case STATE_XIAOZHI_THINKING: return "xiaozhi_thinking";
    case STATE_XIAOZHI_ACTIVE: return "xiaozhi_active";
    case STATE_CONFIG_PORTAL: return "config_portal";
    case STATE_ACTIVATION: return "activation";
    case STATE_OTA_UPDATING: return "ota_updating";
    default: return "unknown";
  }
}
