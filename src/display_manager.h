#pragma once
#include <Arduino.h>
#include <LovyanGFX.hpp>
#include <time.h>
#include "types.h"
#include "config.h"
#include "pet_themes.h"

// 屏幕驱动声明
class LGFX : public lgfx::LGFX_Device {
  lgfx::Panel_ST7789 _panel_instance;
  lgfx::Bus_SPI _bus_instance;

public:
  LGFX(void);
};

extern LGFX lcd;
extern LGFX_Sprite canvas;

// 初始化函数
void initDisplay();
void initBacklight();
void initColors();

// 多宠物主题热切换与夜间躺平模式控制 (持久化至 NVS)
void setPetTheme(PetThemeId theme, bool persist = true);
void setPetThemeBySlug(const String& slug, bool persist = true);
PetThemeId getPetTheme();
const char* getPetThemeSlug();
void setNightAutoTheme(bool enabled, bool persist = true);
bool getNightAutoTheme();
void setForceNightPreview(bool enabled);
bool getForceNightPreview();

// 硬件 PWM 平滑背光调光与自适应微暗省电
void initBacklightPWM();
void setBacklightBrightness(uint8_t brightness);
uint8_t getBacklightBrightness();
void setMaxBrightness(uint8_t brightness);
uint8_t getMaxBrightness();
void updateBacklightAutoDim(unsigned long lastActivityMs);

// UI 核心渲染视图
void renderBootMascot(int frame, const char* statusText = "启动中...");
void renderWifiConfigScreen(const String& apSsid, const String& apPassword, const String& apIp, int animFrame);
void renderActivationScreen(const String& code, const String& consoleUrl, const String& activateUrl,
                            const String& statusText, bool serverFound, int animFrame);
void renderOtaProgressScreen(const String& version, int percent, const String& statusText);
void renderStandbyDashboard(const struct tm& timeinfo);
bool isNightDashboard(const struct tm& timeinfo);
void animatePetDashboard(bool waking, float micRms = 0.0f);
void renderFullMonthCalendar();
void renderPcMonitorScreen(const PcStats& stats);
void renderXiaozhiScreen(XiaozhiUIPhase phase, int remainingSec = 0, float micRMS = 0.0f);
void renderScreenDiagnosticFrame(int frameIndex);

// 矢量微表情与图形组件
void drawXiaozhiEyes(int centerX, int centerY, XiaozhiUIPhase phase, float audioRms);
void drawLuluFace(int cx, int cy, LuluEmotion emotion, bool blinking, int mouthHeight, bool isChat = false);
void drawFluidWave(int startX, int cy, int totalW, float energy, uint16_t colPrimary, uint16_t colSecondary);
void drawBatteryIndicator(int x, int y);
void drawWeatherIcon(int x, int y, int code);

// 排班数据映射与日期匹配辅助
bool matchDateInText(const String& s, int targetMonth, int targetDay, int targetYear = 0);
int getShiftPriority(const String& s);
ShiftBadge getShiftBadge(const String& text);
String formatShiftDisplay(const String& raw);
DayShiftInfo getShiftForDay(int targetDay, int targetMonth, int targetYear = 0);
String normalizeScheduleDate(const String& rawText);
void sortTodoList();
