#include "bootstrap_client.h"
#include <WiFi.h>
#include <WiFiUdp.h>
#include <WiFiClient.h>
#include <WiFiClientSecure.h>
#include <HTTPClient.h>
#include <HTTPUpdate.h>
#include <ESPmDNS.h>
#include <ArduinoJson.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include "config.h"
#include "app_state.h"
#include "audio_manager.h"
#include "display_manager.h"
#include "event_bus.h"
#include "network_manager.h"
#include "ws_gateway.h"

static SemaphoreHandle_t bootMutex = NULL;
static ActivationUiState actUi;
static OtaUiState otaUi;
static String activeChallenge = "";
static String discoveredServerUrl = "";
static bool mdnsStarted = false;
static bool bootstrapSynced = false;
static unsigned long lastBootstrapPollMs = 0;
static int consecutivePollFailures = 0;

static bool pendingOtaFlag = false;
static String pendingOtaUrl = "";
static String pendingOtaVersion = "";

static void ensureBootMutex() {
  if (!bootMutex) {
    bootMutex = xSemaphoreCreateRecursiveMutex();
  }
}

static bool lockBoot(TickType_t ticks = pdMS_TO_TICKS(150)) {
  ensureBootMutex();
  return bootMutex && (xSemaphoreTakeRecursive(bootMutex, ticks) == pdTRUE);
}

static void unlockBoot() {
  if (bootMutex) xSemaphoreGiveRecursive(bootMutex);
}

void initBootstrapClient() {
  ensureBootMutex();
  if (lockBoot()) {
    actUi = ActivationUiState();
    actUi.activated = (getGatewayToken().length() >= 16 && getWsGatewayUrl().length() > 0);
    actUi.serverUrl = getCustomServerUrl();
    discoveredServerUrl = actUi.serverUrl;
    bootstrapSynced = false;
    consecutivePollFailures = 0;
    unlockBoot();
  }
}

ActivationUiState getActivationUiState() {
  ActivationUiState copy;
  if (lockBoot()) {
    copy = actUi;
    unlockBoot();
  }
  return copy;
}

OtaUiState getOtaUiState() {
  OtaUiState copy;
  if (lockBoot()) {
    copy = otaUi;
    unlockBoot();
  }
  return copy;
}

bool isDeviceBound() {
  return getGatewayToken().length() >= 16;
}

String getResolvedServerUrl() {
  String out;
  if (lockBoot()) {
    out = discoveredServerUrl;
    unlockBoot();
  }
  return out;
}

void resetBootstrapDiscovery() {
  if (lockBoot()) {
    if (getCustomServerUrl().length() == 0) {
      discoveredServerUrl = "";
    }
    bootstrapSynced = false;
    consecutivePollFailures = 0;
    unlockBoot();
  }
}

void handleDeviceUnbound() {
  Serial.println("[BOOTSTRAP] 收到服务端解绑指令，清除本地设备令牌并进入重新激活模式");
  clearDeviceBinding();
  setWsGatewayUrl("");
  if (lockBoot()) {
    actUi.activated = false;
    actUi.code = "";
    actUi.statusText = "设备已解绑，正在获取新激活码...";
    activeChallenge = "";
    bootstrapSynced = false;
    lastBootstrapPollMs = 0;
    unlockBoot();
  }
  postSystemEvent(SYS_EVT_ENTER_ACTIVATION);
}

void requestHttpOtaUpdate(const String& url, const String& version) {
  if (url.length() == 0) return;
  if (lockBoot()) {
    pendingOtaUrl = url;
    pendingOtaVersion = version;
    pendingOtaFlag = true;
    otaUi.active = true;
    otaUi.version = version;
    otaUi.percent = 0;
    otaUi.statusText = "正在连接固件服务器...";
    unlockBoot();
  }
  postSystemEvent(SYS_EVT_OTA_REQUESTED);
}

// 1. 局域网 UDP 广播自动发现
static String discoverViaUdp() {
  WiFiUDP udp;
  if (!udp.begin(0)) return "";

  IPAddress bcast(255, 255, 255, 255);
  const char* probe = "SMARTDESK_DISCOVER_V1";
  for (int attempt = 0; attempt < 2; ++attempt) {
    udp.beginPacket(bcast, DISCOVERY_UDP_PORT);
    udp.write((const uint8_t*)probe, strlen(probe));
    udp.endPacket();

    unsigned long start = millis();
    while (millis() - start < 650) {
      int pktLen = udp.parsePacket();
      if (pktLen > 0 && pktLen < 512) {
        char buf[512];
        int n = udp.read(buf, sizeof(buf) - 1);
        if (n > 0) {
          buf[n] = '\0';
          JsonDocument doc;
          if (!deserializeJson(doc, buf) && doc["service"] == "smartdesk") {
            String url = doc["server_url"].as<String>();
            url.trim();
            if (url.length() > 0) {
              udp.stop();
              Serial.printf("[DISCOVERY] UDP 发现 SmartDesk Server: %s\n", url.c_str());
              return url;
            }
          }
        }
      }
      vTaskDelay(pdMS_TO_TICKS(15));
    }
  }
  udp.stop();
  return "";
}

// 2. 局域网 mDNS (_smartdesk._tcp.local) 自动发现
static String discoverViaMdns() {
  if (!mdnsStarted) {
    String devId = getDeviceId();
    devId.replace(":", "");
    String host = "smartdesk-" + devId.substring(max(0, (int)devId.length() - 6));
    mdnsStarted = MDNS.begin(host.c_str());
  }
  if (!mdnsStarted) return "";
  int n = MDNS.queryService("smartdesk", "tcp");
  if (n > 0) {
    IPAddress ip = MDNS.address(0);
    uint16_t port = MDNS.port(0);
    if (ip != IPAddress(0, 0, 0, 0) && port > 0) {
      String url = "http://" + ip.toString() + ":" + String(port);
      Serial.printf("[DISCOVERY] mDNS 发现 SmartDesk Server: %s\n", url.c_str());
      return url;
    }
  }
  return "";
}

static String resolveServerBaseUrl() {
  String custom = getCustomServerUrl();
  if (custom.length() > 0) {
    while (custom.endsWith("/")) custom.remove(custom.length() - 1);
    return custom;
  }
  if (discoveredServerUrl.length() > 0) {
    return discoveredServerUrl;
  }
  String found = discoverViaUdp();
  if (found.length() == 0) {
    found = discoverViaMdns();
  }
  if (found.length() > 0 && lockBoot()) {
    discoveredServerUrl = found;
    actUi.serverFound = true;
    actUi.serverUrl = found;
    unlockBoot();
  }
  return found;
}

static void applySyncedConfig(JsonObject cfg) {
  if (cfg.isNull()) return;
  if (cfg["volume"].is<int>()) {
    setSpeakerVolume(cfg["volume"].as<int>());
  }
  if (cfg["brightness"].is<int>()) {
    setMaxBrightness((uint8_t)constrain(cfg["brightness"].as<int>(), 20, 255));
  }
  if (cfg["auto_carousel"].is<bool>()) {
    autoCarousel = cfg["auto_carousel"].as<bool>();
  }
  if (cfg["city_name"].is<String>()) {
    WeatherInfo w = getWeatherSafe();
    w.city = cfg["city_name"].as<String>();
    setWeatherSafe(w);
  }
}

static void executePendingHttpOta() {
  String url;
  String ver;
  if (lockBoot()) {
    if (!pendingOtaFlag) {
      unlockBoot();
      return;
    }
    pendingOtaFlag = false;
    url = pendingOtaUrl;
    ver = pendingOtaVersion;
    unlockBoot();
  }

  Serial.printf("[HTTP OTA] 开始无线升级 v%s <- %s\n", ver.c_str(), url.c_str());
  setAudioAborted(true);
  stopStreamingAudio();

  httpUpdate.rebootOnUpdate(false);
  httpUpdate.onProgress([](int cur, int total) {
    int pct = (total > 0) ? (cur * 100 / total) : 0;
    if (lockBoot()) {
      otaUi.percent = constrain(pct, 0, 100);
      otaUi.statusText = "正在下载并写入固件...";
      unlockBoot();
    }
  });

  t_httpUpdate_return ret = HTTP_UPDATE_FAILED;
  if (url.startsWith("https://")) {
    WiFiClientSecure client;
    client.useBuiltinCACertBundle();
    ret = httpUpdate.update(client, url, FIRMWARE_VERSION);
  } else {
    WiFiClient client;
    ret = httpUpdate.update(client, url, FIRMWARE_VERSION);
  }

  if (ret == HTTP_UPDATE_OK) {
    Serial.println("[HTTP OTA] 升级成功！即将重启进入新固件...");
    if (lockBoot()) {
      otaUi.percent = 100;
      otaUi.statusText = "升级成功，正在重启...";
      unlockBoot();
    }
    scheduleSystemRestart(1200);
  } else {
    String err = httpUpdate.getLastErrorString();
    Serial.printf("[HTTP OTA] 升级失败 (%d): %s\n", httpUpdate.getLastError(), err.c_str());
    if (lockBoot()) {
      otaUi.statusText = "升级失败: " + err;
      otaUi.active = false;
      unlockBoot();
    }
    vTaskDelay(pdMS_TO_TICKS(2500));
    postSystemEvent(SYS_EVT_VIEW_SWITCH_CLOCK);
  }
}

static bool pollOtaBootstrapOnce() {
  String baseUrl = resolveServerBaseUrl();
  if (baseUrl.length() == 0) {
    if (lockBoot()) {
      actUi.serverFound = false;
      actUi.statusText = "正在寻找局域网 SmartDesk 服务端...";
      unlockBoot();
    }
    return false;
  }

  String endpoint = baseUrl + "/api/ota";
  String payload = "";
  int httpCode = -1;

  JsonDocument reqDoc;
  reqDoc["mac_address"] = getDeviceId();
  reqDoc["client_id"] = getClientId();
  reqDoc["firmware_version"] = FIRMWARE_VERSION;
  reqDoc["board_type"] = BOARD_NAME;
  if (activeChallenge.length() > 0) {
    reqDoc["challenge"] = activeChallenge;
  }
  String reqBody;
  serializeJson(reqDoc, reqBody);

  // 注意：client 必须声明在 HTTPClient 之前，确保 ~HTTPClient() 先于 ~WiFiClient() 析构！
  auto runPost = [&](auto& client) -> bool {
    HTTPClient http;
    if (!http.begin(client, endpoint)) return false;
    http.setTimeout(5000);
    http.addHeader("Content-Type", "application/json");
    http.addHeader("Device-Id", getDeviceId());
    http.addHeader("Client-Id", getClientId());
    http.addHeader("Firmware-Version", FIRMWARE_VERSION);
    http.addHeader("Board-Type", BOARD_NAME);
    String tok = getGatewayToken();
    if (tok.length() >= 16) {
      http.addHeader("Authorization", "Bearer " + tok);
    }
    httpCode = http.POST(reqBody);
    if (httpCode == 200) {
      payload = http.getString();
    }
    http.end();
    return true;
  };

  bool began = false;
  if (endpoint.startsWith("https://")) {
    WiFiClientSecure secureClient;
    secureClient.useBuiltinCACertBundle();
    began = runPost(secureClient);
  } else {
    WiFiClient plainClient;
    began = runPost(plainClient);
  }
  if (!began) return false;

  if (httpCode != 200) {
    Serial.printf("[BOOTSTRAP] POST %s 失败: HTTP %d\n", endpoint.c_str(), httpCode);
    consecutivePollFailures++;
    if (consecutivePollFailures >= 3 && getCustomServerUrl().length() == 0) {
      // 路由器可能已重新分配服务端 IP，清除缓存以重新发现
      discoveredServerUrl = "";
      consecutivePollFailures = 0;
    }
    return false;
  }
  consecutivePollFailures = 0;

  JsonDocument resp;
  if (deserializeJson(resp, payload)) {
    return false;
  }

  String status = resp["status"].as<String>();
  if (status == "pending_activation") {
    JsonObject act = resp["activation"].as<JsonObject>();
    String code = act["code"].as<String>();
    String challenge = act["challenge"].as<String>();
    String consoleUrl = act["console_url"].as<String>();
    String activateUrl = act["activate_url"].as<String>();

    if (lockBoot()) {
      actUi.serverFound = true;
      actUi.activated = false;
      actUi.serverUrl = baseUrl;
      actUi.code = code;
      actUi.consoleUrl = consoleUrl.length() > 0 ? consoleUrl : baseUrl;
      actUi.activateUrl = activateUrl.length() > 0 ? activateUrl : actUi.consoleUrl;
      actUi.statusText = "打开控制台输入下方 6 位激活码";
      activeChallenge = challenge;
      unlockBoot();
    }
    Serial.printf("[BOOTSTRAP] 等待绑定激活码: %s (控制台: %s)\n", code.c_str(), consoleUrl.c_str());
    if (currentState != STATE_ACTIVATION && currentState != STATE_CONFIG_PORTAL) {
      postSystemEvent(SYS_EVT_ENTER_ACTIVATION);
    }
    return true;
  }

  if (status == "activated" || status == "bound") {
    String newToken = resp["device_token"].as<String>();
    if (newToken.length() >= 16) {
      saveDeviceToken(newToken);
      Serial.println("[BOOTSTRAP] ✅ 激活成功！已持久化设备专属令牌");
    }

    String wsUrl = resp["websocket"]["url"].as<String>();
    if (wsUrl.length() > 0 && wsUrl != getWsGatewayUrl()) {
      setWsGatewayUrl(wsUrl);
    } else if (newToken.length() >= 16 && wsUrl.length() > 0) {
      setWsGatewayUrl(wsUrl);
    }

    applySyncedConfig(resp["config"].as<JsonObject>());

    if (lockBoot()) {
      actUi.serverFound = true;
      actUi.activated = true;
      actUi.code = "";
      activeChallenge = "";
      bootstrapSynced = true;
      unlockBoot();
    }

    if (status == "activated" || currentState == STATE_ACTIVATION) {
      postSystemEvent(SYS_EVT_ACTIVATED);
    }

    // 检查是否有强制 OTA 更新
    bool forceOta = resp["firmware"]["force"] | false;
    String fwUrl = resp["firmware"]["url"].as<String>();
    String fwVer = resp["firmware"]["version"].as<String>();
    if (forceOta && fwUrl.length() > 0 && fwVer != FIRMWARE_VERSION) {
      requestHttpOtaUpdate(fwUrl, fwVer);
    }
    return true;
  }

  return false;
}

void processBootstrapLoop() {
  if (!isWiFiConnected() || isConfigPortalActive()) return;

  if (pendingOtaFlag) {
    executePendingHttpOta();
    return;
  }

  unsigned long now = millis();
  // 已绑定且 WS 在线后，仅需每隔 10 分钟检查一次 OTA / 配置
  if (bootstrapSynced && isDeviceBound() && isWsConnected()) {
    if (now - lastBootstrapPollMs < 600000UL) return;
  } else if (isDeviceBound() && bootstrapSynced && !isWsConnected()) {
    // 已绑定但 WS 失联超 25 秒，重新探测服务端 IP（防止路由器更换电脑 IP）
    if (now - lastBootstrapPollMs < 25000UL) return;
    if (getCustomServerUrl().length() == 0) {
      discoveredServerUrl = "";
    }
  } else {
    // 尚未完成引导或正在等待用户输入 6 位激活码：每 3 秒轮询一次
    if (lastBootstrapPollMs != 0 && now - lastBootstrapPollMs < 3000UL) return;
  }

  lastBootstrapPollMs = now;
  pollOtaBootstrapOnce();
}
