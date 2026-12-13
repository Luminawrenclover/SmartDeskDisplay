#include "ws_gateway.h"
#include <ArduinoJson.h>
#include <Preferences.h>
#include <freertos/FreeRTOS.h>
#include <freertos/semphr.h>
#include <freertos/queue.h>
#include <freertos/task.h>
#include "audio_manager.h"
#include "vad_manager.h"
#include "event_bus.h"
#include "ble_manager.h"
#include "utf8_utils.h"
#include "app_state.h"
#include "bootstrap_client.h"
#include "network_manager.h"
#include "display_manager.h"

static websockets::WebsocketsClient wsClient;
static bool wsConnected = false;
static String wsSessionId = "";
static unsigned long lastWsAttempt = 0;
static unsigned long lastWsActivity = 0;
static unsigned long lastPingSent = 0;
static unsigned long lastTelemetrySent = 0;
static String wsGatewayUrl = "";
static SemaphoreHandle_t wsMutex = NULL;
static volatile bool ttsNetworkFinished = false;
static volatile uint32_t wsConnectionCount = 0;
static std::vector<String> dynamicWakeWords;

struct BleActionJob {
  String requestId;
  String action;
  String app;
  String query;
  String text;
  uint8_t keycode;
  uint8_t modifier;
  int dx;
  int dy;
  int wheel;
  uint8_t button;
  uint32_t durationMs;
  bool sendAck;
  uint32_t connectionGeneration;
  unsigned long queuedAt;
};

static QueueHandle_t bleActionQueue = NULL;
static TaskHandle_t bleWorkerHandle = NULL;

static void ensureWsMutex();

static void sendIphoneActionResult(const String& requestId, const String& action,
                                   bool connected, bool mouseSubscribed,
                                   const String& error = "") {
  if (!wsConnected) return;
  JsonDocument resp;
  resp["type"] = "iphone_action_result";
  resp["request_id"] = requestId;
  resp["action"] = action;
  resp["status"] = error.length() == 0 ? "ok" : "error";
  resp["connected"] = connected;
  resp["mouse_subscribed"] = mouseSubscribed;
  if (error.length() > 0) resp["error"] = error;

  String out;
  serializeJson(resp, out);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    wsClient.send(out);
    xSemaphoreGiveRecursive(wsMutex);
  }
}

static void sendIphoneTasksResult(const String& requestId) {
  if (!wsConnected) return;
  JsonDocument resp;
  resp["type"] = "iphone_action_result";
  resp["request_id"] = requestId;
  resp["action"] = "get_tasks";
  resp["status"] = "ok";
  JsonArray arr = resp["tasks"].to<JsonArray>();
  std::vector<TodoItem> copy;
  if (!getTodoListCopy(copy)) {
    BleStatus status = getBleStatus();
    sendIphoneActionResult(requestId, "get_tasks", status.connected, status.mouseSubscribed, "task_list_busy");
    return;
  }
  for (const auto& item : copy) {
    JsonObject obj = arr.add<JsonObject>();
    obj["text"] = item.text;
    obj["done"] = item.done;
  }
  String out;
  serializeJson(resp, out);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    wsClient.send(out);
    xSemaphoreGiveRecursive(wsMutex);
  }
}

static void bleActionWorkerTask(void* param) {
  while (true) {
    BleActionJob* job = nullptr;
    if (xQueueReceive(bleActionQueue, &job, portMAX_DELAY) == pdTRUE && job) {
      // Commands from a closed WebSocket must never leak into a new session.
      if (!wsConnected || job->connectionGeneration != wsConnectionCount) {
        delete job;
        continue;
      }
      BleStatus st = getBleStatus();
      bool mouseAction = job->action == "mouse_move" || job->action == "mouse_click" ||
                         job->action == "mouse_double_click" || job->action == "mouse_drag" ||
                         job->action == "mouse_scroll";
      String error = "";
      if (millis() - job->queuedAt > 3000) {
        error = "ble_job_expired";
      } else if (!st.connected) {
        error = "iphone_not_connected";
      } else if (job->dx < -4096 || job->dx > 4096 || job->dy < -4096 || job->dy > 4096 ||
                 job->wheel < -127 || job->wheel > 127 ||
                 (job->action == "mouse_drag" && (job->durationMs < 50 || job->durationMs > 2000))) {
        error = "invalid_action_parameters";
      } else if (mouseAction && !st.mouseSubscribed) {
        error = "mouse_not_subscribed";
      } else if (mouseAction) {
        bool ok = false;
        if (job->action == "mouse_move") ok = ble_move_mouse(job->dx, job->dy, job->wheel);
        else if (job->action == "mouse_click") ok = ble_click_mouse(job->button, 1);
        else if (job->action == "mouse_double_click") ok = ble_click_mouse(job->button, 2);
        else if (job->action == "mouse_drag") ok = ble_drag_mouse(job->dx, job->dy, job->durationMs, job->button);
        else if (job->action == "mouse_scroll") ok = ble_scroll_mouse(job->wheel != 0 ? job->wheel : job->dy);
        if (!ok) error = "action_failed";
      } else if (job->action == "type_text") {
        if (job->text.length() == 0 || job->text.length() > 64) {
          error = "invalid_text_length";
        } else {
          for (size_t i = 0; i < job->text.length(); ++i) {
            uint8_t ch = (uint8_t)job->text[i];
            if ((ch < 32 && ch != '\t' && ch != '\n' && ch != '\r') || ch > 126) {
              error = "unsupported_text_encoding";
              break;
            }
          }
          if (error.length() == 0) ble_type_string(job->text.c_str());
        }
      } else if (job->action == "key_press") {
        ble_send_key(job->keycode, job->modifier, 60);
      } else if (job->action == "open_app" || job->action == "search_content") {
        String target = (job->action == "search_content") ? job->query : job->app;
        if (!iphoneControl(job->action, target, true)) error = "action_failed";
      } else {
        if (!iphoneControl(job->action, "")) {
          error = "unsupported_action";
        }
      }
      if (job->sendAck && wsConnected && job->connectionGeneration == wsConnectionCount) {
        BleStatus latest = getBleStatus();
        sendIphoneActionResult(job->requestId, job->action, latest.connected, latest.mouseSubscribed, error);
      }
      delete job;
    }
  }
}

static bool enqueueBleActionJob(BleActionJob* job) {
  job->connectionGeneration = wsConnectionCount;
  job->queuedAt = millis();
  if (!bleActionQueue) {
    bleActionQueue = xQueueCreate(8, sizeof(BleActionJob*));
  }
  if (!bleWorkerHandle && bleActionQueue) {
    xTaskCreatePinnedToCore(bleActionWorkerTask, "BleWorkerTask", 6144, NULL, 1, &bleWorkerHandle, 1);
  }
  if (bleWorkerHandle && bleActionQueue && xQueueSend(bleActionQueue, &job, 0) == pdTRUE) {
    return true;
  }
  delete job;
  return false;
}

static void ensureWsMutex() {
  if (!wsMutex) {
    wsMutex = xSemaphoreCreateRecursiveMutex();
  }
}

bool isWsConnected() { return wsConnected; }
String getWsSessionId() { return wsSessionId; }
String getWsGatewayUrl() { return wsGatewayUrl; }
uint32_t getWsConnectionCount() { return wsConnectionCount; }
unsigned long getLastWsActivityMs() { return lastWsActivity; }
bool isTtsNetworkFinished() { return ttsNetworkFinished; }
void setTtsNetworkFinished(bool finished) { ttsNetworkFinished = finished; }

static void syncWsAuthHeaders() {
  wsClient.addHeader("Authorization", String("Bearer ") + getGatewayToken());
  wsClient.addHeader("Device-Id", getDeviceId());
  wsClient.addHeader("Client-Id", getClientId());
}

static void wsSendDeviceStatus() {
  if (!wsConnected) return;
  BleStatus ble = getBleStatus();
  BatteryInfo bat = getBatterySafe();
  JsonDocument doc;
  doc["type"] = "device_status";
  doc["firmware_version"] = FIRMWARE_VERSION;
  doc["board"] = BOARD_NAME;
  doc["uptime_ms"] = millis();
  doc["state_name"] = getSystemStateName(currentState);
  doc["heap_free"] = (uint32_t)ESP.getFreeHeap();
  doc["psram_free"] = (uint32_t)ESP.getFreePsram();
  doc["wifi_rssi"] = isWiFiConnected() ? WiFi.RSSI() : 0;
  doc["wifi_ip"] = isWiFiConnected() ? WiFi.localIP().toString() : "";
  doc["ble_connected"] = ble.connected;
  doc["mouse_subscribed"] = ble.mouseSubscribed > 0;
  doc["battery_percent"] = bat.percentage;
  doc["battery_voltage"] = serialized(String(bat.voltage, 2));
  doc["volume"] = getSpeakerVolume();
  doc["brightness"] = getMaxBrightness();
  doc["pet_theme"] = getPetThemeSlug();
  doc["night_auto_theme"] = getNightAutoTheme();
  doc["running_partition"] = getRunningPartitionLabel();
  String out;
  serializeJson(doc, out);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(80)) == pdTRUE) {
    wsClient.send(out);
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void setWsGatewayUrl(const String& url) {
  wsGatewayUrl = url;
  Preferences prefs;
  if (prefs.begin("gateway", false)) {
    prefs.putString("ws_url", wsGatewayUrl);
    prefs.end();
  }

  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    if (wsConnected) {
      wsClient.close();
      wsConnected = false;
    }
    syncWsAuthHeaders();
    if (isWiFiConnected() && !isConfigPortalActive() &&
        wsGatewayUrl.length() > 0 && getGatewayToken().length() >= 16) {
      wsClient.connect(wsGatewayUrl.c_str());
    }
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendHello() {
  if (!wsConnected) return;
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
    wsClient.send(String("{\"type\":\"hello\",\"version\":1,\"firmware\":\"") +
                  FIRMWARE_VERSION +
                  "\",\"board\":\"" + BOARD_NAME +
                  "\",\"transport\":\"websocket\",\"audio_params\":{\"format\":\"pcm\",\"sample_rate\":16000,\"channels\":1,\"frame_duration\":60}}");
    xSemaphoreGiveRecursive(wsMutex);
  }
}

bool wsSendWakeCheck(const int16_t* pcm_data, int sample_count) {
  if (!wsConnected || !pcm_data || sample_count <= 0) return false;
  setTtsNetworkFinished(false);
  // 发送完整唤醒录音，避免“唤醒词 + 问题”同句输入时问题尾部被截断。
  int sendSamples = min(sample_count, MAX_RECORD_SAMPLES);
  size_t totalBytes = (size_t)sendSamples * sizeof(int16_t);
  size_t off = 0;
  const char* rawPtr = (const char*)pcm_data;
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(300)) != pdTRUE) return false;
  bool sent = wsClient.send("{\"type\":\"wake_start\"}");
  while (sent && off < totalBytes) {
    size_t chunk = min((size_t)3840, totalBytes - off);
    sent = wsConnected && wsClient.sendBinary(rawPtr + off, chunk);
    off += chunk;
  }
  sent = sent && wsConnected && wsClient.send("{\"type\":\"wake_check\"}");
  xSemaphoreGiveRecursive(wsMutex);
  return sent;
}

void wsSendListenStart() {
  if (!wsConnected) return;
  setTtsNetworkFinished(false);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(200)) == pdTRUE) {
    wsClient.send("{\"type\":\"listen\",\"state\":\"start\",\"mode\":\"auto\"}");
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendListenStop() {
  if (!wsConnected) return;
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(200)) == pdTRUE) {
    wsClient.send("{\"type\":\"listen\",\"state\":\"stop\"}");
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendAudioChunk(const int16_t* chunk, size_t sampleCount) {
  if (!wsConnected || !chunk || sampleCount == 0) return;
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(200)) == pdTRUE) {
    wsClient.sendBinary((const char*)chunk, sampleCount * sizeof(int16_t));
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendAudioBytes(const char* data, size_t len) {
  if (!wsConnected || !data || len == 0) return;
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(200)) == pdTRUE) {
    wsClient.sendBinary(data, len);
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendQuery(const String& text) {
  if (!wsConnected) return;
  setTtsNetworkFinished(false);
  String qJson = "{\"type\":\"query\",\"text\":\"" + escapeJson(text) + "\"}";
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
    wsClient.send(qJson);
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void wsSendAbort() {
  if (!wsConnected) return;
  setAudioAborted(true);
  setTtsNetworkFinished(false);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
    wsClient.send("{\"type\":\"abort\"}");
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void initWebSocketClient() {
  Preferences prefs;
  if (prefs.begin("gateway", true)) {
    wsGatewayUrl = prefs.getString("ws_url", "");
    prefs.end();
  }

  wsClient.onMessage([](websockets::WebsocketsMessage msg) {
    lastWsActivity = millis();
    if (msg.isText()) {
      String txt = msg.data();
      JsonDocument doc;
      DeserializationError err = deserializeJson(doc, txt);
      if (err) return;
      String mtype = doc["type"].as<String>();

      if (mtype == "hello") {
        wsSessionId = doc["session_id"].as<String>();
        Serial.printf("[WS] 握手成功, session_id: %s\n", wsSessionId.c_str());
      } else if (mtype == "wake_check") {
        bool isWake = doc["wake"].as<bool>();
        String recQuery = doc["text"].as<String>();
        if (currentState != STATE_THINKING_WAKE) {
          Serial.printf("[WS WAKE CHECK] 忽略过期唤醒回执 (当前状态=%s, wake=%d)\n",
                        getSystemStateName(currentState), isWake ? 1 : 0);
        } else if (isWake) {
          Serial.printf("[WS WAKE CHECK] 成功识别唤醒词! 文字: 「%s」\n", recQuery.c_str());
          dialogueTurns = 1;
          resetPreroll();
          lastAudioId = "";

          String cleanCmd = recQuery;
          cleanCmd.trim();
          // 仅剥离句首唤醒词和前导称呼，避免误删正文中出现的“你好/嘿/嗨”
          const char* wakePrefixes[] = {
            "嘿，噜噜", "嘿,噜噜", "嘿噜噜", "你好噜噜", "你好，噜噜",
            "嘿，鲁鲁", "嘿鲁鲁", "嘿，罗鲁", "嘿罗鲁",
            "嘿，露露", "嘿露露", "嘿，小智", "嘿小智", "你好小智", "你好，小智",
            "嗨，噜噜", "嗨噜噜", "嗨，露露", "嗨露露",
            "小助手", "小智", "噜噜", "鲁鲁", "罗鲁", "露露", "璐璐", "撸撸", "路路", "陆陆",
            "lulu", "Lulu", "LULU", "嘿", "嗨"
          };
          const char* separators[] = {"，", "。", "！", "？", "：", "、", ",", ".", "!", "?", ":", "#"};
          bool stripped = true;
          while (stripped) {
            stripped = false;
            cleanCmd.trim();
            for (const char* separator : separators) {
              if (cleanCmd.startsWith(separator)) {
                cleanCmd.remove(0, strlen(separator));
                stripped = true;
                break;
              }
            }
            if (stripped) continue;
            for (const String& dyn : dynamicWakeWords) {
              if (dyn.length() > 0 && cleanCmd.startsWith(dyn)) {
                cleanCmd = cleanCmd.substring(dyn.length());
                stripped = true;
                break;
              }
            }
            if (stripped) continue;
            for (const char* kw : wakePrefixes) {
              if (cleanCmd.startsWith(kw)) {
                cleanCmd = cleanCmd.substring(strlen(kw));
                stripped = true;
                break;
              }
            }
          }
          cleanCmd.replace("#", "");
          cleanCmd.trim();

          if (cleanCmd.length() > 0) {
            setCurrentUserQuery(cleanCmd);
            wsSendQuery(cleanCmd);
            currentState = STATE_XIAOZHI_THINKING;
            stateEnterTime = millis();
            setLuluReplyText("...");
            typeWriterChars = 3;
            needRedraw = true;
          } else {
            currentState = STATE_XIAOZHI_LISTENING;
            stateEnterTime = millis();
            resetVadSpeechState();
            setLuluReplyText("请讲，正在听...");
            typeWriterChars = utf8CountChars(getLuluReplyText());
            needRedraw = true;
          }
        } else {
          Serial.printf("[WS WAKE CHECK] 未包含唤醒词: 「%s」，静默保持待机看板\n", recQuery.c_str());
          currentState = targetStandbyState;
          lastClockUpdate = 0;
          wakeCooldownUntil = millis() + 400;
          resetPreroll();
          resetVadSpeechState();
          needRedraw = true;
        }
      } else if (mtype == "stt") {
        String sttText = cleanChineseText(doc["text"].as<String>());
        setCurrentUserQuery(sttText);
        Serial.printf("[WS STT] 识别: %s\n", sttText.c_str());
        currentState = STATE_XIAOZHI_THINKING;
        autoCarouselPauseUntil = millis() + 60000;
        stateEnterTime = millis();
        setLuluReplyText("...");
        typeWriterChars = 3;
        needRedraw = true;
      } else if (mtype == "llm") {
        String newEmo = doc["emotion"].as<String>();
        setAiEmotion(newEmo);
        Serial.printf("[WS LLM] 表情更新为: %s\n", newEmo.c_str());
        if (newEmo == "thinking") {
          currentState = STATE_XIAOZHI_THINKING;
          if (doc["status_text"].is<String>()) {
            String statusText = cleanChineseText(doc["status_text"].as<String>());
            if (statusText.length() > 0) {
              setLuluReplyText(statusText);
              typeWriterChars = utf8CountChars(statusText);
            }
          }
        }
        autoCarouselPauseUntil = millis() + 60000;
        stateEnterTime = millis();
        needRedraw = true;
      } else if (mtype == "tts") {
        String state = doc["state"].as<String>();
        if (state == "sentence_start" || state == "start") {
          setAudioAborted(false);
          setTtsNetworkFinished(false);
          String ttsText = doc["text"].as<String>();
          String cleanText = cleanChineseText(ttsText);
          uint32_t pcmBytes = doc["pcm_bytes"] | 0U;
          if (currentState == STATE_XIAOZHI_ACTIVE) {
            appendLuluReplyText(cleanText, pcmBytes);
          } else {
            setLuluReplyText(cleanText, pcmBytes);
            currentState = STATE_XIAOZHI_ACTIVE;
          }
          autoCarouselPauseUntil = millis() + 60000;
          stateEnterTime = millis();
          typeWriterChars = utf8CountChars(getLuluReplyText());
          // 不在此处提前打开 I2S TX，由 audioPlayTask 收到首批 PCM 字节时自动无缝解静音，杜绝超前静音竞态与吞字！
          needRedraw = true;
          postSystemEvent(SYS_EVT_TTS_SENTENCE_START);
        } else if (state == "stop") {
          if (currentState == STATE_XIAOZHI_THINKING) {
            Serial.println("[WS TTS] 思考态收到 stop (无语音下发/杂音过滤)，退出思考...");
            setTtsNetworkFinished(false);
            setLuluReplyText("没听清，请再说一遍吧~");
            typeWriterChars = utf8CountChars(getLuluReplyText());
            currentState = STATE_XIAOZHI_LISTENING;
            stateEnterTime = millis();
            triggerVadGuardWindow(400);
            resetVadSpeechState();
            needRedraw = true;
          } else {
            setTtsNetworkFinished(true);
            Serial.println("[WS TTS] 网关所有音频下发完毕，等待本地播放队列完整播完...");
          }
        }
      } else if (mtype == "iot") {
        String cmd = doc["command"].as<String>();
        if (cmd == "add_schedule") {
          String title = doc["title"].as<String>();
          // Reject oversize UTF-8 titles whole; byte slicing could split a
          // Chinese character and silently save a different task.
          if (title.length() == 0 || title.length() > 160) {
            Serial.println("[IOT] 拒绝添加日程：标题须为 1~160 UTF-8 字节");
            return;
          }
          String normTitle = normalizeScheduleDate(cleanChineseText(title));
          if (normTitle.length() == 0 || normTitle.length() > 160) {
            Serial.println("[IOT] 拒绝添加日程：归一化后的标题超长或为空");
            return;
          }
          if (!addTodoItemSafe({normTitle, false})) {
            Serial.println("[IOT] 日程列表繁忙，未添加任务");
            return;
          }
          sortTodoList();
          bool saved = saveTasks();
          postSystemEvent(SYS_EVT_TASK_LIST_UPDATED);
          Serial.println(saved ? "[IOT] 语音日程已添加并保存" : "[IOT] 日程已加入内存，但持久化失败");
        } else if (cmd == "set_volume") {
          int v = doc["volume"].as<int>();
          setSpeakerVolume(v);
          postSystemEvent(SYS_EVT_VOLUME_CHANGED, v);
          Serial.printf("[IOT] 语音调节音量为: %d%%\n", v);
        } else if (cmd == "switch_view") {
          String view = doc["view"].as<String>();
          if (view == "calendar") {
            postSystemEvent(SYS_EVT_VIEW_SWITCH_CALENDAR);
            Serial.println("[IOT] 语音指令：切入全月排班日历大屏");
          } else if (view == "pc_monitor" || view == "pc" || view == "monitor") {
            postSystemEvent(SYS_EVT_VIEW_SWITCH_PC_MONITOR);
            Serial.println("[IOT] 语音指令：切入电脑性能监控看板");
          } else if (view == "night" || view == "sleep") {
            setForceNightPreview(true);
            postSystemEvent(SYS_EVT_VIEW_SWITCH_CLOCK);
            Serial.println("[IOT] 指令：切入深夜躺平预览屏");
          } else if (view == "clock" || view == "dashboard") {
            setForceNightPreview(false);
            postSystemEvent(SYS_EVT_VIEW_SWITCH_CLOCK);
            Serial.println("[IOT] 语音指令：切回待机时钟看板");
          }
        } else if (cmd == "set_theme") {
          String slug = doc["pet_theme"].is<String>() ? doc["pet_theme"].as<String>() : "";
          int nightFlag = -1;
          if (doc["night_auto_theme"].is<bool>()) {
            nightFlag = doc["night_auto_theme"].as<bool>() ? 1 : 0;
          }
          setForceNightPreview(false);
          postSystemEvent(SYS_EVT_THEME_CHANGED, nightFlag, slug.length() > 0 ? slug.c_str() : nullptr);
          Serial.printf("[IOT] 热切换宠物主题: slug=%s, night_auto=%d\n", slug.c_str(), nightFlag);
        } else if (cmd == "clear_schedule") {
          clearTodoListSafe();
          saveTasks();
          postSystemEvent(SYS_EVT_TASK_LIST_UPDATED);
          Serial.println("[IOT] 语音清空所有日程");
        } else if (cmd == "set_brightness") {
          int b = doc["brightness"].as<int>();
          postSystemEvent(SYS_EVT_BRIGHTNESS_CHANGED, constrain(b, 20, 255));
        } else if (cmd == "set_carousel") {
          bool en = doc["enabled"] | true;
          postSystemEvent(SYS_EVT_VIEW_TOGGLE_CAROUSEL, en ? 1 : 0);
        } else if (cmd == "test_speaker") {
          postSystemEvent(SYS_EVT_TEST_SPEAKER, 0);
        } else if (cmd == "diag_start") {
          screenDiagMode = true;
        } else if (cmd == "diag_stop") {
          screenDiagMode = false;
          postSystemEvent(SYS_EVT_VIEW_SWITCH_CLOCK);
        } else if (cmd == "enter_portal") {
          postSystemEvent(SYS_EVT_ENTER_CONFIG_PORTAL);
        } else if (cmd == "reboot") {
          postSystemEvent(SYS_EVT_REBOOT);
        } else if (cmd == "unbind") {
          handleDeviceUnbound();
        } else if (cmd == "ota_update") {
          String otaUrl = doc["url"].as<String>();
          String otaVer = doc["version"].as<String>();
          if (otaUrl.length() > 0) {
            requestHttpOtaUpdate(otaUrl, otaVer);
          }
        } else if (cmd == "control_iphone") {
          String action = doc["action"].as<String>();
          String app = doc["app"].is<String>() ? doc["app"].as<String>() : "";
          String query = doc["query"].is<String>() ? doc["query"].as<String>() : "";
          Serial.printf("[IOT] 收到 iPhone 蓝牙控制指令: action=%s\n", action.c_str());
          BleActionJob* job = new BleActionJob{
            "", action, app, query, "", 0, 0,
            doc["dx"].is<int>() ? doc["dx"].as<int>() : 0,
            doc["dy"].is<int>() ? doc["dy"].as<int>() : 0,
            doc["wheel"].is<int>() ? doc["wheel"].as<int>() : 0,
            (uint8_t)(doc["button"].is<int>() ? doc["button"].as<int>() : 1),
            (uint32_t)(doc["duration_ms"].is<int>() ? doc["duration_ms"].as<int>() : 500),
            false
          };
          enqueueBleActionJob(job);
        } else if (cmd == "iphone_action") {
          // 经由既有 WebSocket 执行或查询设备状态；阻塞的 BLE HID 动作交由独立工作线程异步执行，避免卡住 Core 0。
          String requestId = doc["request_id"].as<String>();
          String action = doc["action"].as<String>();
          if (action.length() == 0) {
            BleStatus st = getBleStatus();
            sendIphoneActionResult(requestId, action, st.connected, st.mouseSubscribed, "missing_action");
          } else if (action == "status") {
            BleStatus st = getBleStatus();
            sendIphoneActionResult(requestId, action, st.connected, st.mouseSubscribed, "");
          } else if (action == "get_tasks") {
            sendIphoneTasksResult(requestId);
          } else {
            BleStatus st = getBleStatus();
            bool mouseAction = action == "mouse_move" || action == "mouse_click" ||
                               action == "mouse_double_click" || action == "mouse_drag" ||
                               action == "mouse_scroll";
            if (!st.connected) {
              sendIphoneActionResult(requestId, action, st.connected, st.mouseSubscribed, "iphone_not_connected");
            } else if (mouseAction && !st.mouseSubscribed) {
              sendIphoneActionResult(requestId, action, st.connected, st.mouseSubscribed, "mouse_not_subscribed");
            } else {
              BleActionJob* job = new BleActionJob{
                requestId,
                action,
                doc["app"].is<String>() ? doc["app"].as<String>() : "",
                doc["query"].is<String>() ? doc["query"].as<String>() : "",
                doc["text"].is<String>() ? doc["text"].as<String>() : "",
                (uint8_t)(doc["keycode"].is<int>() ? doc["keycode"].as<int>() : 0),
                (uint8_t)(doc["modifier"].is<int>() ? doc["modifier"].as<int>() : 0),
                doc["dx"].is<int>() ? doc["dx"].as<int>() : 0,
                doc["dy"].is<int>() ? doc["dy"].as<int>() : 0,
                doc["wheel"].is<int>() ? doc["wheel"].as<int>() : 0,
                (uint8_t)(doc["button"].is<int>() ? doc["button"].as<int>() : 1),
                (uint32_t)(doc["duration_ms"].is<int>() ? doc["duration_ms"].as<int>() : 500),
                true
              };
              if (!enqueueBleActionJob(job)) {
                sendIphoneActionResult(requestId, action, st.connected, st.mouseSubscribed, "ble_queue_full");
              }
            }
          }
        }
      } else if (mtype == "config_sync") {
        if (doc["volume"].is<int>()) {
          setSpeakerVolume(doc["volume"].as<int>());
        }
        if (doc["brightness"].is<int>()) {
          postSystemEvent(SYS_EVT_BRIGHTNESS_CHANGED, constrain(doc["brightness"].as<int>(), 20, 255));
        }
        if (doc["auto_carousel"].is<bool>()) {
          autoCarousel = doc["auto_carousel"].as<bool>();
        }
        if (doc["pet_theme"].is<String>() || doc["night_auto_theme"].is<bool>()) {
          String slug = doc["pet_theme"].is<String>() ? doc["pet_theme"].as<String>() : "";
          int nightFlag = -1;
          if (doc["night_auto_theme"].is<bool>()) {
            nightFlag = doc["night_auto_theme"].as<bool>() ? 1 : 0;
          }
          postSystemEvent(SYS_EVT_THEME_CHANGED, nightFlag, slug.length() > 0 ? slug.c_str() : nullptr);
        }
        if (doc["city_name"].is<String>()) {
          WeatherInfo w = getWeatherSafe();
          w.city = doc["city_name"].as<String>();
          setWeatherSafe(w);
        }
        if (doc["wake_words"].is<JsonArray>()) {
          dynamicWakeWords.clear();
          for (JsonVariant v : doc["wake_words"].as<JsonArray>()) {
            String w = v.as<String>();
            w.trim();
            if (w.length() > 0) dynamicWakeWords.push_back(w);
          }
        }
      } else if (mtype == "weather") {
        WeatherInfo w = getWeatherSafe();
        if (doc["city"].is<String>()) w.city = doc["city"].as<String>();
        w.temp = doc["temp"] | w.temp;
        w.humidity = doc["humidity"] | w.humidity;
        w.code = doc["code"] | w.code;
        w.text = doc["text"].is<String>() ? doc["text"].as<String>() : getWeatherDesc(w.code);
        w.valid = doc["valid"] | true;
        w.lastFetchTime = millis();
        setWeatherSafe(w);
        needRedraw = true;
        lastClockUpdate = 0;
      } else if (mtype == "sync_schedules") {
        if (doc["items"].is<JsonArray>()) {
          std::vector<TodoItem> synced;
          for (JsonVariant v : doc["items"].as<JsonArray>()) {
            if (synced.size() >= 80) break;
            if (v.is<JsonObject>() && v["text"].is<String>()) {
              synced.push_back({v["text"].as<String>(), v["done"] | false});
            }
          }
          setTodoListSafe(synced);
          sortTodoList();
          saveTasks();
          postSystemEvent(SYS_EVT_TASK_LIST_UPDATED);
          Serial.printf("[SYNC] 已从服务端同步 %u 条日程并缓存至 NVS\n", (unsigned)synced.size());
        }
      } else if (mtype == "pc_stats") {
        PcStats s;
        s.cpu = doc["cpu"].is<int>() ? doc["cpu"].as<int>() : -1;
        s.mem = doc["mem"].is<int>() ? doc["mem"].as<int>() : -1;
        s.netDown = doc["net_down"].is<int>() ? doc["net_down"].as<int>() : -1;
        s.netUp = doc["net_up"].is<int>() ? doc["net_up"].as<int>() : -1;
        s.temp = doc["temp"].is<int>() ? doc["temp"].as<int>() : -1;
        s.valid = !doc["available"].is<bool>() || doc["available"].as<bool>();
        s.lastUpdateTime = millis();
        setPcStatsSafe(s);
        if (currentState == STATE_PC_MONITOR) {
          needRedraw = true;
        }
      }
    } else if (msg.isBinary()) {
      pushAudioStreamData((const uint8_t*)msg.rawData().data(), msg.rawData().size());
    }
  });

  wsClient.onEvent([](websockets::WebsocketsEvent event, websockets::WSInterfaceString data) {
    lastWsActivity = millis();
    if (event == websockets::WebsocketsEvent::ConnectionOpened) {
      Serial.println("[WS] 成功连上本地 XiaoZhi WebSocket 极速网关!");
      wsConnected = true;
      wsConnectionCount = wsConnectionCount + 1;
      lastPingSent = millis();
      lastTelemetrySent = 0;
      wsSendHello();
      wsSendDeviceStatus();
    } else if (event == websockets::WebsocketsEvent::ConnectionClosed) {
      Serial.println("[WS] 与 XiaoZhi 极速网关连接断开");
      if (currentState == STATE_XIAOZHI_ACTIVE) setTtsNetworkFinished(true);
      wsConnected = false;
      wsSessionId = "";
    } else if (event == websockets::WebsocketsEvent::GotPong || event == websockets::WebsocketsEvent::GotPing) {
      lastWsActivity = millis();
    }
  });

  lastWsAttempt = millis();
  syncWsAuthHeaders();
  if (wsGatewayUrl.length() == 0 || getGatewayToken().length() < 16) {
    Serial.println("[WS] 等待自动发现与激活绑定后连接 WebSocket");
    return;
  }
  Serial.println("[WS] 正在连接 XiaoZhi 极速网关: " + wsGatewayUrl);
  ensureWsMutex();
  if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
    wsClient.connect(wsGatewayUrl.c_str());
    xSemaphoreGiveRecursive(wsMutex);
  }
}

void pollWebSocket() {
  if (isWiFiConnected()) {
    ensureWsMutex();
    if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(15)) == pdTRUE) {
      wsClient.poll();
      xSemaphoreGiveRecursive(wsMutex);
    }
  }
}

void checkWebSocketReconnect() {
  if (!isWiFiConnected()) return;
  if (wsGatewayUrl.length() == 0 || getGatewayToken().length() < 16) return;
  unsigned long now = millis();

  if (wsConnected) {
    if (now - lastTelemetrySent > 15000) {
      lastTelemetrySent = now;
      wsSendDeviceStatus();
    }
    // 1. 定期发送心跳 Ping (每 15 秒)
    if (now - lastPingSent > 15000) {
      lastPingSent = now;
      ensureWsMutex();
      if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(30)) == pdTRUE) {
        wsClient.ping();
        xSemaphoreGiveRecursive(wsMutex);
      }
    }

    // 2. 检测 TCP 半开死连接 (超过 35 秒未收到任何消息或 Pong 响应，使用有符号差值防跨核微倒挂下溢)
    long wsIdleDiff = (long)(millis() - lastWsActivity);
    if (wsIdleDiff > 35000L) {
      Serial.println("[WS] ⚠️ 心跳超时（35秒未收到网关响应，半开死连接）主动断开重连...");
      wsConnected = false;
      wsSessionId = "";
      ensureWsMutex();
      if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        wsClient.close();
        xSemaphoreGiveRecursive(wsMutex);
      }
    }
  } else {
    // 未连接态，每 5 秒自动重连
    if (now - lastWsAttempt > 5000) {
      lastWsAttempt = now;
      ensureWsMutex();
      if (xSemaphoreTakeRecursive(wsMutex, pdMS_TO_TICKS(50)) == pdTRUE) {
        if (wsClient.available()) {
          wsClient.close();
        }
        syncWsAuthHeaders();
        Serial.println("[WS] 正在重新连接 SmartDesk 网关: " + wsGatewayUrl);
        wsClient.connect(wsGatewayUrl.c_str());
        xSemaphoreGiveRecursive(wsMutex);
      }
    }
  }
}
