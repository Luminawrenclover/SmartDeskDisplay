#pragma once
#include <Arduino.h>
#include <WiFi.h>
#include <time.h>
#include <functional>
#include "types.h"
#include "config.h"

// Wi-Fi 与系统配置
extern String wifiSsid;
extern String wifiPass;
extern String gatewayToken;

void initNetworkConfig();
bool saveWifiPortalConfig(const String& ssid, const String& pass, const String& customServerUrl,
                          bool updatePass = true);
bool saveDeviceToken(const String& token);
void clearDeviceBinding();

String getDeviceId();
String getClientId();
String getCustomServerUrl();
String getGatewayToken();

bool connectWiFi(int maxRetries = 60, std::function<void(int retry)> onProgress = nullptr);
bool isWiFiConnected();
void checkWiFiReconnect();
void startNetworkBackgroundTasks();

// 极简热点配网 (SoftAP & Captive Portal)
bool isConfigPortalActive();
bool isConfigPortalAutoFallback();
void markPortalClientActivity();
void startConfigPortal(bool autoFallback = false);
void stopConfigPortal(bool reconnectSta = true);
void processDnsRequests();
String getApSsid();
String getApIp();
String getApPassword();
String getLastWifiFailReason();

String getRunningPartitionLabel();
String getOtaImageState();
bool confirmOtaHealthIfStable();
void startWifiScanAsync();
String getWifiScanAsyncStatusJson();
void scheduleSystemRestart(unsigned long delayMs);

// NTP 时间
void initTimeSync();
bool getLocalTimeInfo(struct tm& outTm);

// 天气描述映射（天气数值由服务端经 WebSocket 推送）
String getWeatherDesc(int code);

// 电池电源采样
void initBattery();
void updateBatteryStatus();
void saveBatteryConfig(int pin, float divider);

// 排班任务本地离线缓存（由服务端同步并落盘 NVS）
void loadTasks();
bool saveTasks();
