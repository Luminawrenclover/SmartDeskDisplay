#pragma once
#include <Arduino.h>

// 小智式引导与激活客户端：
// 1) mDNS + UDP 广播自动发现局域网 SmartDesk Server（零 IP 配置）
// 2) POST /api/ota 获取 6 位激活码 / 下发专属 device_token / 同步初始配置
// 3) 无线 HTTP OTA 固件升级
struct ActivationUiState {
  bool serverFound = false;
  bool activated = false;
  String serverUrl = "";
  String consoleUrl = "";
  String activateUrl = "";
  String code = "";
  String statusText = "正在自动寻找局域网服务端...";
};

struct OtaUiState {
  bool active = false;
  String version = "";
  int percent = 0;
  String statusText = "准备升级...";
};

void initBootstrapClient();
void processBootstrapLoop();

ActivationUiState getActivationUiState();
OtaUiState getOtaUiState();

bool isDeviceBound();
String getResolvedServerUrl();
void resetBootstrapDiscovery();
void requestHttpOtaUpdate(const String& url, const String& version);
void handleDeviceUnbound();
