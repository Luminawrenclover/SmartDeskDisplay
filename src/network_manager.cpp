#include "network_manager.h"
#include <Preferences.h>
#include <ArduinoJson.h>
#include <DNSServer.h>
#include <esp_system.h>
#include <esp_mac.h>
#include <esp_ota_ops.h>
#include <esp_wifi.h>
#include <nvs.h>
#include <vector>
#include <algorithm>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include "app_state.h"
#include "audio_manager.h"
#include "bootstrap_client.h"
#include "event_bus.h"
#include "ws_gateway.h"
#include "web_portal.h"
#include "display_manager.h"

String wifiSsid = DEFAULT_WIFI_SSID;
String wifiPass = DEFAULT_WIFI_PASS;
String gatewayToken = "";

static String customServerUrl = DEFAULT_SERVER_URL;
static String deviceIdStr = "";
static String clientIdStr = "";
static String apSsidStr = "SmartDesk-Setup";
static String apPassword = "";

static SemaphoreHandle_t nvsMutex = NULL;
static volatile bool portalTransitioning = false;
static bool configPortalActive = false;
static bool configPortalAutoFallback = false;
static unsigned long lastPortalClientActivityMs = 0;
static unsigned long lastFallbackReconnectMs = 0;
static bool wifiEventRegistered = false;
static volatile uint8_t lastWifiDisconnectReason = 0;
static String lastWifiFailReason = "";
static bool wifiServicesSynced = false;
static DNSServer dnsServer;
static volatile bool restartPending = false;
static volatile unsigned long restartScheduledAt = 0;

static bool otaHealthConfirmed = false;
static unsigned long bootStableSince = 0;
static bool wifiScanAsyncRunning = false;
static bool wifiScanHasCache = false;
static unsigned long wifiScanStartedAt = 0;
static String wifiScanAsyncPayload = "{\"running\":false,\"networks\":[]}";

static void ensureNvsMutex() {
  if (!nvsMutex) {
    nvsMutex = xSemaphoreCreateRecursiveMutex();
  }
}

static bool lockNvs(TickType_t waitTicks = pdMS_TO_TICKS(300)) {
  ensureNvsMutex();
  return nvsMutex && (xSemaphoreTakeRecursive(nvsMutex, waitTicks) == pdTRUE);
}

static void unlockNvs() {
  if (nvsMutex) {
    xSemaphoreGiveRecursive(nvsMutex);
  }
}

static String randomHex(size_t bytes) {
  String out;
  out.reserve(bytes * 2);
  for (size_t i = 0; i < bytes; ++i) {
    char buf[3];
    snprintf(buf, sizeof(buf), "%02x", (unsigned int)(esp_random() & 0xFF));
    out += buf;
  }
  return out;
}

static String translateWifiFailReason(uint8_t reason) {
  switch (reason) {
    case 0:
      return "连接超时，路由器可能尚未就绪";
    case WIFI_REASON_NO_AP_FOUND:
      return "未找到该 2.4GHz Wi-Fi（请确认路由器已开启 2.4G 频段）";
    case WIFI_REASON_AUTH_FAIL:
    case WIFI_REASON_4WAY_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_HANDSHAKE_TIMEOUT:
    case WIFI_REASON_MIC_FAILURE:
    case WIFI_REASON_AKMP_INVALID:
    case WIFI_REASON_GROUP_CIPHER_INVALID:
    case WIFI_REASON_PAIRWISE_CIPHER_INVALID:
      return "Wi-Fi 密码错误或加密方式不兼容";
    case WIFI_REASON_BEACON_TIMEOUT:
    case WIFI_REASON_ASSOC_FAIL:
    case WIFI_REASON_CONNECTION_FAIL:
      return "信号较弱或路由器拒绝连接，请重试";
    default:
      return "连接中断 (错误码 " + String(reason) + ")";
  }
}

static void ensureWifiEventRegistered() {
  if (wifiEventRegistered) return;
  wifiEventRegistered = true;
  WiFi.onEvent([](WiFiEvent_t event, WiFiEventInfo_t info) {
    if (event == ARDUINO_EVENT_WIFI_STA_DISCONNECTED) {
      lastWifiDisconnectReason = info.wifi_sta_disconnected.reason;
    } else if (event == ARDUINO_EVENT_WIFI_STA_GOT_IP) {
      lastWifiDisconnectReason = 0;
      lastWifiFailReason = "";
    }
  });
}

void initNetworkConfig() {
  ensureNvsMutex();
  ensureWifiEventRegistered();
  WiFi.persistent(false);
  WiFi.mode(WIFI_STA);

  uint8_t mac[6] = {0};
  if (esp_read_mac(mac, ESP_MAC_WIFI_STA) == ESP_OK) {
    char macBuf[18];
    snprintf(macBuf, sizeof(macBuf), "%02X:%02X:%02X:%02X:%02X:%02X",
             mac[0], mac[1], mac[2], mac[3], mac[4], mac[5]);
    deviceIdStr = String(macBuf);
  } else {
    deviceIdStr = WiFi.macAddress();
    deviceIdStr.toUpperCase();
  }
  String shortMac = deviceIdStr;
  shortMac.replace(":", "");
  if (shortMac.length() >= 4) {
    apSsidStr = "SmartDesk-" + shortMac.substring(shortMac.length() - 4);
  }

  if (lockNvs()) {
    Preferences prefs;
    if (prefs.begin("sys_cfg", true)) {
      wifiSsid        = prefs.getString("ssid", DEFAULT_WIFI_SSID);
      wifiPass        = prefs.getString("pass", DEFAULT_WIFI_PASS);
      customServerUrl = prefs.getString("srv_url", DEFAULT_SERVER_URL);
      gatewayToken    = prefs.getString("gw_token", "");
      clientIdStr     = prefs.getString("client_id", "");
      prefs.end();
    }
    if (clientIdStr.length() < 16) {
      clientIdStr = randomHex(16);
      if (prefs.begin("sys_cfg", false)) {
        prefs.putString("client_id", clientIdStr);
        prefs.end();
      }
    }
    unlockNvs();
  }

  // 生成 8 位热点配网密码（屏幕同时展示 Wi-Fi 二维码，扫码即可一键直连无需手输）
  uint32_t pin = esp_random() % 100000000UL;
  char pinBuf[9];
  snprintf(pinBuf, sizeof(pinBuf), "%08lu", (unsigned long)pin);
  apPassword = pinBuf;

  Serial.printf("[CFG] Device-Id=%s, SSID='%s', custom_server='%s', bound=%s\n",
                deviceIdStr.c_str(), wifiSsid.c_str(), customServerUrl.c_str(),
                gatewayToken.length() >= 16 ? "YES" : "NO");
}

bool saveWifiPortalConfig(const String& ssid, const String& pass, const String& serverUrl, bool updatePass) {
  if (!lockNvs()) return false;
  Preferences prefs;
  if (!prefs.begin("sys_cfg", false)) {
    unlockNvs();
    return false;
  }

  bool ok = true;
  String targetSsid = ssid.length() > 0 ? ssid : wifiSsid;
  String targetPass = updatePass ? pass : wifiPass;
  String targetSrv = serverUrl;
  targetSrv.trim();
  while (targetSrv.endsWith("/")) targetSrv.remove(targetSrv.length() - 1);

  if (targetSsid.length() > 0 && prefs.putString("ssid", targetSsid) != targetSsid.length()) {
    ok = false;
  }
  if (updatePass) {
    if (targetPass.length() == 0) {
      prefs.putString("pass", "");
    } else if (prefs.putString("pass", targetPass) != targetPass.length()) {
      ok = false;
    }
  }
  prefs.putString("srv_url", targetSrv);
  prefs.end();

  if (ok) {
    wifiSsid = targetSsid;
    wifiPass = targetPass;
    customServerUrl = targetSrv;
    Serial.printf("[CFG] 配网保存成功: SSID='%s', server='%s'\n",
                  wifiSsid.c_str(), customServerUrl.length() > 0 ? customServerUrl.c_str() : "(自动发现)");
  }
  unlockNvs();
  return ok;
}

bool saveDeviceToken(const String& token) {
  if (token.length() < 16 || !lockNvs()) return false;
  Preferences prefs;
  if (!prefs.begin("sys_cfg", false)) {
    unlockNvs();
    return false;
  }
  bool ok = prefs.putString("gw_token", token) == token.length();
  prefs.end();
  if (ok) gatewayToken = token;
  unlockNvs();
  return ok;
}

void clearDeviceBinding() {
  if (!lockNvs()) return;
  Preferences prefs;
  if (prefs.begin("sys_cfg", false)) {
    prefs.putString("gw_token", "");
    prefs.end();
  }
  gatewayToken = "";
  unlockNvs();
}

String getDeviceId() { return deviceIdStr; }
String getClientId() { return clientIdStr; }
String getCustomServerUrl() { return customServerUrl; }
String getGatewayToken() { return gatewayToken; }

bool connectWiFi(int maxRetries, std::function<void(int retry)> onProgress) {
  ensureWifiEventRegistered();
  WiFi.persistent(false);
  WiFi.setAutoReconnect(true);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);

  if (wifiSsid.length() == 0) {
    lastWifiFailReason = "尚未配置 Wi-Fi";
    return false;
  }

  lastWifiDisconnectReason = 0;
  lastWifiFailReason = "";
  Serial.printf("[WIFI] 正在连接: %s\n", wifiSsid.c_str());

  WiFi.disconnect(false);
  delay(60);
  if (wifiPass.length() > 0) {
    WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
  } else {
    WiFi.begin(wifiSsid.c_str());
  }

  int halfPoint = max(15, maxRetries / 2);
  bool retried = false;
  for (int retry = 0; retry < maxRetries; ++retry) {
    if (WiFi.status() == WL_CONNECTED) {
      WiFi.setSleep(false);
      lastWifiDisconnectReason = 0;
      lastWifiFailReason = "";
      Serial.printf("\n[WIFI] 已连上! IP=%s, RSSI=%d dBm\n",
                    WiFi.localIP().toString().c_str(), WiFi.RSSI());
      return true;
    }
    if (!retried && retry == halfPoint) {
      retried = true;
      WiFi.disconnect(false);
      delay(150);
      if (wifiPass.length() > 0) WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
      else WiFi.begin(wifiSsid.c_str());
    }
    if (onProgress) onProgress(retry);
    delay(180);
  }

  lastWifiFailReason = translateWifiFailReason(lastWifiDisconnectReason);
  Serial.printf("\n[WIFI] 连接失败: %s\n", lastWifiFailReason.c_str());
  return false;
}

bool isWiFiConnected() { return WiFi.status() == WL_CONNECTED; }
bool isConfigPortalActive() { return configPortalActive; }
bool isConfigPortalAutoFallback() { return configPortalActive && configPortalAutoFallback; }
void markPortalClientActivity() { lastPortalClientActivityMs = millis(); }
String getApSsid() { return apSsidStr; }
String getApIp() { return "192.168.4.1"; }
String getApPassword() { return apPassword; }
String getLastWifiFailReason() { return lastWifiFailReason; }

String getRunningPartitionLabel() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  return running ? String(running->label) : "unknown";
}

String getOtaImageState() {
  const esp_partition_t* running = esp_ota_get_running_partition();
  esp_ota_img_states_t state;
  if (!running || esp_ota_get_state_partition(running, &state) != ESP_OK) return "unknown";
  switch (state) {
    case ESP_OTA_IMG_NEW: return "new";
    case ESP_OTA_IMG_PENDING_VERIFY: return "pending_verify";
    case ESP_OTA_IMG_VALID: return "valid";
    case ESP_OTA_IMG_INVALID: return "invalid";
    case ESP_OTA_IMG_ABORTED: return "aborted";
    default: return "undefined";
  }
}

bool confirmOtaHealthIfStable() {
  if (otaHealthConfirmed) return true;
  unsigned long now = millis();
  if (bootStableSince == 0) {
    bootStableSince = now;
    return false;
  }
  if (now - bootStableSince < 30000 || ESP.getFreeHeap() < 30000) return false;

  const esp_partition_t* running = esp_ota_get_running_partition();
  esp_ota_img_states_t state;
  if (running && esp_ota_get_state_partition(running, &state) == ESP_OK &&
      state == ESP_OTA_IMG_PENDING_VERIFY) {
    esp_err_t err = esp_ota_mark_app_valid_cancel_rollback();
    Serial.printf("[OTA] 健康自检确认: %s\n", err == ESP_OK ? "OK" : "FAILED");
    if (err != ESP_OK) return false;
  }
  otaHealthConfirmed = true;
  return true;
}

void scheduleSystemRestart(unsigned long delayMs) {
  restartScheduledAt = millis() + delayMs;
  restartPending = true;
}

void processDnsRequests() {
  if (configPortalActive) dnsServer.processNextRequest();
}

static String buildWifiScanResultsJson(int n);

void startConfigPortal(bool autoFallback) {
  if (configPortalActive || portalTransitioning) {
    if (!autoFallback) configPortalAutoFallback = false;
    return;
  }
  portalTransitioning = true;
  vTaskDelay(pdMS_TO_TICKS(30));

  // 关键防闪退优化：开启 SoftAP 之前先在 STA 模式下完成一次 Wi-Fi 预扫描并缓存！
  // 手机连上热点弹出 Captive Portal 时直接读取内存缓存，避免打开页面瞬间离频扫描踢掉手机。
  WiFi.persistent(false);
  WiFi.setSleep(false);
  WiFi.disconnect(false);
  delay(40);
  WiFi.mode(WIFI_STA);
  Serial.println("[PORTAL] 正在开启热点前预扫描周边 2.4GHz Wi-Fi...");
  int found = WiFi.scanNetworks(false, false, false, 120);
  if (found >= 0) {
    wifiScanAsyncPayload = "{\"running\":false,\"networks\":" + buildWifiScanResultsJson(found) + "}";
    wifiScanHasCache = true;
    Serial.printf("[PORTAL] 预扫描完成，缓存 %d 个 Wi-Fi 网络\n", found);
  } else {
    wifiScanAsyncPayload = "{\"running\":false,\"networks\":[]}";
    wifiScanHasCache = false;
  }
  WiFi.scanDelete();
  wifiScanAsyncRunning = false;

  configPortalActive = true;
  configPortalAutoFallback = autoFallback;
  lastFallbackReconnectMs = millis();
  lastPortalClientActivityMs = 0;

  // 非自动兜底模式使用纯 WIFI_AP，避免 STA 后台漫游干扰 SoftAP 信标导致手机闪退
  WiFi.mode(autoFallback ? WIFI_AP_STA : WIFI_AP);
  WiFi.setSleep(false);
  IPAddress apIp(192, 168, 4, 1);
  IPAddress netmask(255, 255, 255, 0);
  WiFi.softAPConfig(apIp, apIp, netmask);
  WiFi.softAP(apSsidStr.c_str(), apPassword.c_str(), 6, 0, 4);

  dnsServer.setErrorReplyCode(DNSReplyCode::NoError);
  dnsServer.start(53, "*", apIp);
  setupWebServer();
  portalTransitioning = false;

  Serial.printf("[PORTAL] 配网热点已开启: %s (密码: %s, 信道 6, IP: 192.168.4.1)\n",
                apSsidStr.c_str(), apPassword.c_str());
}

void stopConfigPortal(bool reconnectSta) {
  if (!configPortalActive) return;
  configPortalActive = false;
  configPortalAutoFallback = false;
  dnsServer.stop();
  stopWebServer();
  WiFi.softAPdisconnect(true);
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);
  if (reconnectSta && WiFi.status() != WL_CONNECTED && wifiSsid.length() > 0) {
    if (wifiPass.length() > 0) WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
    else WiFi.begin(wifiSsid.c_str());
  }
}

static String buildWifiScanResultsJson(int n) {
  struct NetItem { String ssid; int32_t rssi; bool secure; };
  std::vector<NetItem> list;
  for (int i = 0; i < n; ++i) {
    String s = WiFi.SSID(i);
    if (s.length() == 0) continue;
    int32_t r = WiFi.RSSI(i);
    bool sec = (WiFi.encryptionType(i) != WIFI_AUTH_OPEN);
    bool found = false;
    for (auto& item : list) {
      if (item.ssid == s) {
        if (r > item.rssi) { item.rssi = r; item.secure = sec; }
        found = true;
        break;
      }
    }
    if (!found) list.push_back({s, r, sec});
  }
  std::sort(list.begin(), list.end(), [](const NetItem& a, const NetItem& b) {
    return a.rssi > b.rssi;
  });
  JsonDocument doc;
  JsonArray arr = doc.to<JsonArray>();
  for (const auto& item : list) {
    JsonObject obj = arr.add<JsonObject>();
    obj["ssid"] = item.ssid;
    obj["rssi"] = item.rssi;
    obj["secure"] = item.secure;
  }
  String out;
  serializeJson(doc, out);
  return out;
}

void startWifiScanAsync() {
  if (wifiScanAsyncRunning) return;
  if (configPortalActive && WiFi.getMode() == WIFI_AP) {
    WiFi.mode(WIFI_AP_STA);
    WiFi.setSleep(false);
  } else if (WiFi.getMode() == WIFI_OFF) {
    WiFi.mode(WIFI_STA);
  }
  wifiScanAsyncRunning = true;
  wifiScanStartedAt = millis();
  wifiScanAsyncPayload = "{\"running\":true,\"networks\":[]}";
  // 短驻留扫描 (90ms/信道)，最大程度避免 SoftAP 失联导致手机配网页闪退
  WiFi.scanNetworks(true, false, false, 90);
}

String getWifiScanAsyncStatusJson() {
  if (!wifiScanAsyncRunning) return wifiScanAsyncPayload;
  int n = WiFi.scanComplete();
  if (n == WIFI_SCAN_RUNNING) {
    if (millis() - wifiScanStartedAt > 18000) {
      WiFi.scanDelete();
      wifiScanAsyncRunning = false;
      wifiScanAsyncPayload = "{\"running\":false,\"error\":\"timeout\",\"networks\":[]}";
    }
    return wifiScanAsyncPayload;
  }
  wifiScanAsyncRunning = false;
  if (n < 0) {
    WiFi.scanDelete();
    wifiScanAsyncPayload = "{\"running\":false,\"error\":\"scan_failed\",\"networks\":[]}";
    return wifiScanAsyncPayload;
  }
  String networks = buildWifiScanResultsJson(n);
  wifiScanAsyncPayload = "{\"running\":false,\"networks\":" + networks + "}";
  WiFi.scanDelete();
  return wifiScanAsyncPayload;
}

void checkWiFiReconnect() {
  static unsigned long lastCheck = 0;
  static uint8_t reconnectAttempts = 0;
  unsigned long now = millis();
  if (now - lastCheck < 10000) return;
  lastCheck = now;
  if (wifiSsid.length() == 0) return;

  if (WiFi.status() != WL_CONNECTED) {
    reconnectAttempts++;
    if (reconnectAttempts % 3 == 0) {
      WiFi.disconnect(false);
      delay(40);
      if (wifiPass.length() > 0) WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
      else WiFi.begin(wifiSsid.c_str());
    } else {
      WiFi.reconnect();
    }
  } else {
    reconnectAttempts = 0;
  }
}

void initTimeSync() {
  wifiServicesSynced = true;
  configTime(GMT_OFFSET_SEC, DAYLIGHT_OFFSET_SEC, NTP_SERVER1, NTP_SERVER2, NTP_SERVER3);
}

bool getLocalTimeInfo(struct tm& outTm) {
  return getLocalTime(&outTm, 50);
}

String getWeatherDesc(int code) {
  switch (code) {
    case 0: return "晴天";
    case 1: return "多云";
    case 2: case 3: return "阴天";
    case 45: case 48: return "有雾";
    case 51: case 53: case 55: return "细雨";
    case 61: case 63: return "小雨";
    case 65: return "大雨";
    case 71: case 73: case 75: return "下雪";
    case 80: case 81: case 82: return "阵雨";
    case 95: case 96: case 99: return "雷雨";
    default: return "晴天";
  }
}

void initBattery() {
  BatteryInfo b = getBatterySafe();
  if (lockNvs()) {
    Preferences prefs;
    if (prefs.begin("bat_cfg", true)) {
      b.adcPin = prefs.getInt("pin", DEFAULT_BAT_ADC_PIN);
      b.dividerRatio = prefs.getFloat("div", 2.0f);
      prefs.end();
    }
    unlockNvs();
  }
  setBatterySafe(b);
  pinMode(b.adcPin, INPUT);
  analogReadResolution(12);
  updateBatteryStatus();
}

void updateBatteryStatus() {
  static unsigned long lastBatSample = 0;
  unsigned long now = millis();
  if (now - lastBatSample < 2500 && lastBatSample != 0) return;
  lastBatSample = now;

  BatteryInfo b = getBatterySafe();
  uint32_t rawMv = analogReadMilliVolts(b.adcPin);
  if (rawMv < 350) {
    b.isUsbPowered = true;
    b.isCharging = false;
    b.voltage = 5.0f;
    b.percentage = 100;
    setBatterySafe(b);
    return;
  }
  float v = (rawMv * b.dividerRatio) / 1000.0f;
  b.voltage = (b.voltage <= 0.1f) ? v : (b.voltage * 0.7f + v * 0.3f);
  b.percentage = constrain((int)((b.voltage - 3.40f) / (4.20f - 3.40f) * 100.0f), 0, 100);
  b.isCharging = (b.voltage > 4.25f);
  b.isUsbPowered = (b.voltage > 4.45f);
  setBatterySafe(b);
}

void saveBatteryConfig(int pin, float divider) {
  if (pin < 1 || pin > 20 || pin == LCD_BL_PIN || pin == LCD_PIN_RST || pin == LCD_PIN_DC ||
      pin == LCD_PIN_CS || pin == LCD_PIN_MOSI || pin == LCD_PIN_SCLK ||
      pin == I2S_MIC_WS || pin == I2S_MIC_SCK || pin == I2S_MIC_SD ||
      pin == SPK_SD_PIN || pin == SPK_GAIN_PIN ||
      pin == DEFAULT_SPK_BCLK || pin == DEFAULT_SPK_LRC || pin == DEFAULT_SPK_DIN) {
    return;
  }
  if (divider < 0.5f || divider > 10.0f) return;
  BatteryInfo b = getBatterySafe();
  b.adcPin = pin;
  b.dividerRatio = divider;
  setBatterySafe(b);
  pinMode(b.adcPin, INPUT);
  if (lockNvs()) {
    Preferences prefs;
    if (prefs.begin("bat_cfg", false)) {
      prefs.putInt("pin", b.adcPin);
      prefs.putFloat("div", b.dividerRatio);
      prefs.end();
    }
    unlockNvs();
  }
}

bool saveTasks() {
  if (!lockNvs()) return false;
  std::vector<TodoItem> copy;
  if (!getTodoListCopy(copy)) {
    unlockNvs();
    return false;
  }
  JsonDocument doc;
  JsonArray arr = doc.to<JsonArray>();
  for (const auto& item : copy) {
    JsonObject obj = arr.add<JsonObject>();
    obj["text"] = item.text;
    obj["done"] = item.done;
  }
  String json;
  serializeJson(doc, json);
  Preferences prefs;
  bool saved = false;
  if (!doc.overflowed() && prefs.begin("todo", false)) {
    saved = prefs.putString("list", json) == json.length();
    prefs.end();
  }
  unlockNvs();
  return saved;
}

void loadTasks() {
  if (!lockNvs()) return;
  Preferences prefs;
  if (!prefs.begin("todo", true)) {
    unlockNvs();
    return;
  }
  String json = prefs.getString("list", "");
  prefs.end();
  unlockNvs();
  if (json.length() == 0) return;

  JsonDocument doc;
  if (deserializeJson(doc, json) || !doc.is<JsonArray>()) return;
  std::vector<TodoItem> loaded;
  for (JsonVariant value : doc.as<JsonArray>()) {
    if (!value.is<JsonObject>() || !value["text"].is<String>()) return;
    loaded.push_back({value["text"].as<String>(), value["done"] | false});
  }
  setTodoListSafe(loaded);
  sortTodoList();
}

static TaskHandle_t networkTaskHandle = NULL;

static void networkTask(void* param) {
  unsigned long lastBatCheck = 0;

  while (true) {
    if (restartPending && (long)(millis() - restartScheduledAt) >= 0) {
      restartPending = false;
      Serial.println("[SYSTEM] 正在重启设备...");
      delay(120);
      ESP.restart();
    }

    if (portalTransitioning) {
      vTaskDelay(pdMS_TO_TICKS(20));
      continue;
    }

    if (configPortalActive) {
      dnsServer.processNextRequest();
      handleWebClient();

      if (configPortalAutoFallback && wifiSsid.length() > 0) {
        if (isWiFiConnected()) {
          stopConfigPortal(false);
          postSystemEvent(isDeviceBound() ? SYS_EVT_VIEW_SWITCH_CLOCK : SYS_EVT_ENTER_ACTIVATION);
        } else {
          unsigned long now = millis();
          bool clientBusy = (WiFi.softAPgetStationNum() > 0) ||
                            (lastPortalClientActivityMs != 0 && (now - lastPortalClientActivityMs < 35000));
          if (!wifiScanAsyncRunning && !clientBusy && (now - lastFallbackReconnectMs > 15000)) {
            lastFallbackReconnectMs = now;
            if (wifiPass.length() > 0) WiFi.begin(wifiSsid.c_str(), wifiPass.c_str());
            else WiFi.begin(wifiSsid.c_str());
          }
        }
      }
    } else if (isWiFiConnected()) {
      if (!wifiServicesSynced) {
        wifiServicesSynced = true;
        WiFi.setSleep(false);
        initTimeSync();
      }
      // 1. 小智式自动发现 + /api/ota 激活引导 + HTTP OTA 升级
      processBootstrapLoop();
      // 2. 双向 WebSocket 通信（语音流 + 天气/日程/配置同步 + IoT 控制）
      pollWebSocket();
      checkWebSocketReconnect();

      unsigned long now = millis();
      if ((currentState == STATE_STANDBY_DASHBOARD || currentState == STATE_FULL_CALENDAR) &&
          (now - lastBatCheck > 5000)) {
        lastBatCheck = now;
        updateBatteryStatus();
      }
    } else {
      checkWiFiReconnect();
    }

    bool fastVoicePoll = (currentState == STATE_XIAOZHI_ACTIVE ||
                          currentState == STATE_XIAOZHI_THINKING ||
                          currentState == STATE_XIAOZHI_LISTENING ||
                          currentState == STATE_THINKING_WAKE);
    vTaskDelay(pdMS_TO_TICKS(fastVoicePoll ? 2 : 10));
  }
}

void startNetworkBackgroundTasks() {
  if (!networkTaskHandle) {
    // 优先级 2（高于 IDLE0 且低于 Wi-Fi/TCP 内核任务），确保流式 TTS 音频帧与唤醒回执低抖动及时消费
    xTaskCreatePinnedToCore(networkTask, "NetIOTask", 16384, NULL, 2, &networkTaskHandle, 0);
  }
}
