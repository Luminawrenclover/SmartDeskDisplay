#pragma once
#include <Arduino.h>
#include <vector>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include "types.h"

// 全局运行时状态声明
extern volatile SystemState currentState;
extern volatile SystemState targetStandbyState;
extern volatile unsigned long stateEnterTime;
extern unsigned long lastClockUpdate;
extern unsigned long wakeCooldownUntil;

extern String luluReplyText;
extern String currentUserQuery;
extern String currentAiEmotion;
extern int typeWriterChars;
extern int dialogueTurns;
extern String lastAudioId;
extern String lastContextReply;
extern std::vector<ChatTurn> chatHistory;

extern bool pendingCalendarSwitch;
extern bool pendingClockSwitch;
extern bool pendingPcSwitch;
extern bool autoCarousel;
extern unsigned long autoCarouselPauseUntil;

extern std::vector<TodoItem> todoList;
extern WeatherInfo weather;
extern BatteryInfo battery;
extern PcStats pcStats;
extern bool needRedraw;

extern volatile bool screenDiagMode;

// 跨核心线程安全初始化与状态管理
void initAppState();
uint32_t getBootCount();
int getLastResetReason();
const char* getResetReasonName(int reason);
bool lockTodoList(TickType_t waitTicks = pdMS_TO_TICKS(200));
void unlockTodoList();

// 待办日程安全操作接口
bool getTodoListCopy(std::vector<TodoItem>& out);
std::vector<TodoItem> getTodoListCopy();
bool addTodoItemSafe(const TodoItem& item);
bool addTodoItemsBatchSafe(const std::vector<TodoItem>& items);
bool clearTodoListSafe();
bool toggleTodoItemSafe(size_t index, const String& expectedText = "");
bool deleteTodoItemSafe(size_t index, const String& expectedText = "");
size_t getTodoListCountSafe();
void setTodoListSafe(const std::vector<TodoItem>& items);

// 天气与电池安全操作接口
WeatherInfo getWeatherSafe();
void setWeatherSafe(const WeatherInfo& w);
BatteryInfo getBatterySafe();
void setBatterySafe(const BatteryInfo& b);
PcStats getPcStatsSafe();
void setPcStatsSafe(const PcStats& s);

// 对话与情绪安全访问
void setLuluReplyText(const String& text, uint32_t pcmBytes = 0);
void appendLuluReplyText(const String& text, uint32_t pcmBytes = 0);
String getLuluReplyText(size_t* playingByte = nullptr);

void setAiEmotion(const String& emotion);
String getAiEmotion();
void setCurrentUserQuery(const String& query);
String getCurrentUserQuery();
const char* getSystemStateName(SystemState state);
