#include <Arduino.h>
#include <WiFi.h>
#include <time.h>
#include <cmath>

#include "config.h"
#include "types.h"
#include "app_state.h"
#include "utf8_utils.h"
#include "ble_manager.h"
#include "audio_manager.h"
#include "display_manager.h"
#include "network_manager.h"
#include "bootstrap_client.h"
#include "ws_gateway.h"
#include "web_portal.h"
#include "vad_manager.h"
#include "event_bus.h"

// 麦克风录音与推流时序状态
static bool isVoiceRecording = false;
static unsigned long recordingStartTime = 0;
static unsigned long silenceStartTime = 0;
static volatile float liveVoiceRms = 0.0f;

// 线程安全防溢出、防跨核微倒挂耗时计算 (杜绝 Core 0 与 Core 1 异步刷新导致的无符号下溢 42 亿)
inline unsigned long getElapsedSince(unsigned long startTime) {
  long diff = (long)(millis() - startTime);
  return diff > 0 ? (unsigned long)diff : 0UL;
}

inline bool hasReachedDeadline(unsigned long now, unsigned long deadline) {
  return deadline == 0 || (long)(now - deadline) >= 0;
}

void setup() {
  Serial.begin(115200);
  delay(100);
  // 1. 初始化统一事件总线 (FreeRTOS 队列) 与全局状态互斥锁
  initEventBus();
  initAppState();

  // 2. 初始化物理按键与 ST7789 显示屏（BLE 延后至 Wi-Fi 首连完成后再启动，避免冷启动 2.4GHz 射频竞争）
  pinMode(BOOT_BTN_PIN, INPUT_PULLUP);

  // 3. 初始化 ST7789 显示屏与双缓冲 Sprite (含 LEDC 硬件 PWM 背光)
  initDisplay();

  Serial.printf("\n[BOOT] Free SRAM: %lu bytes (Max Alloc: %lu), Free PSRAM: %lu bytes\n",
                (unsigned long)ESP.getFreeHeap(),
                (unsigned long)ESP.getMaxAllocHeap(),
                (unsigned long)ESP.getFreePsram());

  // 开机灵动动效起始
  int bootFrame = 0;
  for (int i = 0; i < 4; i++) {
    renderBootMascot(bootFrame++);
    delay(50);
  }

  // 4. 初始化硬件外设、VAD 引擎、电池电源与配置
  loadTasks();
  initAudioHardware();
  initVad();
  initBattery();
  initNetworkConfig();

  // 绑定音频播放进度到打字机与声浪（解耦：不执行耗时绘图，避免阻塞音频任务）
  setAudioProgressCallback([](float voiceRms, float progressRatio) {
    liveVoiceRms = voiceRms;
    if (progressRatio > 0.0f) {
      int totalChars = utf8CountChars(getLuluReplyText());
      if (progressRatio >= 1.0f) {
        typeWriterChars = totalChars;
      } else {
        typeWriterChars = constrain((int)(progressRatio * totalChars) + 1, 1, totalChars);
      }
    }
  });

  // 5. 连接 Wi-Fi 或检测开机按键配网
  bool forceConfigPortal = false;
  if (digitalRead(BOOT_BTN_PIN) == LOW) {
    Serial.println("[BOOT] 侦测到开机按住 BOOT 键，保持 1.5 秒进入网页配网模式...");
    unsigned long holdStart = millis();
    while (digitalRead(BOOT_BTN_PIN) == LOW && (millis() - holdStart < 1500)) {
      renderBootMascot(bootFrame++);
      delay(40);
    }
    if (digitalRead(BOOT_BTN_PIN) == LOW) {
      Serial.println("[BOOT] 成功触发开机强制配网！");
      forceConfigPortal = true;
    }
  }

  bool wifiOk = false;
  if (!forceConfigPortal && wifiSsid.length() > 0) {
    wifiOk = connectWiFi(60, [&](int retry) {
      renderBootMascot(bootFrame++, retry >= 30 ? "重试连接 Wi-Fi..." : "连接 Wi-Fi...");
    });
  }

  // Wi-Fi 首次关联完成后再启动 BLE HID，避免冷启动阶段 2.4GHz 射频竞争导致连网超时
  initBleKeyboard();

  // 6. 初始化引导客户端、WebSocket 与 Core 0 网络专属任务
  initBootstrapClient();
  initWebSocketClient();
  startNetworkBackgroundTasks();

  if (wifiOk) {
    initTimeSync();
    playBootChime();
    if (isDeviceBound()) {
      currentState = STATE_STANDBY_DASHBOARD;
    } else {
      Serial.println("[BOOT] 已连网但尚未绑定服务端，进入小智式自动发现与 6 位激活码引导模式");
      currentState = STATE_ACTIVATION;
    }
  } else {
    bool autoFallback = (!forceConfigPortal && wifiSsid.length() > 0);
    Serial.println(autoFallback
                       ? "[BOOT] 已保存 Wi-Fi 暂时未能连上，进入自动兜底配网（后台将继续尝试恢复连接）"
                       : "[BOOT] Wi-Fi 未配置或用户强制配网，开启极简扫码配网热点！");
    startConfigPortal(autoFallback);
    currentState = STATE_CONFIG_PORTAL;
  }

  for (int i = 0; i < 4; i++) {
    renderBootMascot(bootFrame++);
    delay(50);
  }

  stateEnterTime = millis();
}

void loop() {
  unsigned long now = millis();
  static unsigned long lastActivityMs = millis();
  confirmOtaHealthIfStable();

  // ==================== 1. BOOT 按键事件处理 (GPIO 0) ====================
  // 短按 (40ms~1000ms): 投递短按事件 (唤醒 / 打断 / 退出)
  // 长按 (1200ms~3500ms): 投递长按事件 (切换日历 / 时钟)
  // 超长按 (>3500ms): 投递超长按事件 (强制进入 AP 网页配网模式)
  static bool lastBtnState = HIGH;
  static unsigned long btnPressStart = 0;

  int btnReading = digitalRead(BOOT_BTN_PIN);
  if (btnReading == LOW && lastBtnState == HIGH) {
    btnPressStart = now;
    lastBtnState = LOW;
  } else if (btnReading == HIGH && lastBtnState == LOW) {
    unsigned long pressDur = now - btnPressStart;
    lastBtnState = HIGH;

    if (pressDur >= 3500) {
      postSystemEvent(SYS_EVT_BUTTON_VERY_LONG_PRESS);
    } else if (pressDur >= 1200) {
      postSystemEvent(SYS_EVT_BUTTON_LONG_PRESS);
    } else if (pressDur >= 40) {
      postSystemEvent(SYS_EVT_BUTTON_SHORT_PRESS);
    }
  }

  // ==================== 2. 消费统一事件总线 (Event Bus) ====================
  SystemEvent evt;
  while (getSystemEvent(evt, 0)) {
    lastActivityMs = now;
    switch (evt.type) {
      case SYS_EVT_BUTTON_SHORT_PRESS:
        if (currentState == STATE_CONFIG_PORTAL) {
          Serial.println("[KEY] 配网模式下短按 BOOT 键：跳过配网，进入时钟看板");
          stopConfigPortal();
          currentState = STATE_STANDBY_DASHBOARD;
          stateEnterTime = now;
          lastClockUpdate = 0;
          break;
        } else if (currentState == STATE_ACTIVATION) {
          Serial.println("[KEY] 激活引导页短按 BOOT 键：进入离线时钟看板（后台继续等待绑定）");
          currentState = STATE_STANDBY_DASHBOARD;
          stateEnterTime = now;
          lastClockUpdate = 0;
          break;
        } else if (currentState == STATE_OTA_UPDATING) {
          break;
        } else if (currentState == STATE_STANDBY_DASHBOARD || currentState == STATE_FULL_CALENDAR || currentState == STATE_PC_MONITOR) {
          setForceNightPreview(false);
          Serial.println("[KEY] 短按 BOOT 键：立刻唤醒小智对话！");
          setTtsNetworkFinished(false);
          setAudioAborted(false);
          dialogueTurns = 1;
          chatHistory.clear();
          lastAudioId = "";
          currentState = STATE_XIAOZHI_LISTENING;
          stateEnterTime = now;
          isVoiceRecording = false;
          silenceStartTime = 0;
          resetPreroll();
          resetVadSpeechState();
          triggerVadGuardWindow(500);
          setLuluReplyText("请讲，正在听...");
          typeWriterChars = utf8CountChars(getLuluReplyText());
          renderXiaozhiScreen(UI_LISTENING_FOLLOWUP, 8, 0.0f);
        } else if (currentState == STATE_XIAOZHI_LISTENING) {
          Serial.println("[KEY] 倾听中短按 BOOT 键：退出对话，返回待机视图");
          currentState = targetStandbyState;
          if (currentState == STATE_FULL_CALENDAR || currentState == STATE_PC_MONITOR) {
            needRedraw = true;
          }
          lastClockUpdate = 0;
          resetVadSpeechState();
        } else if (currentState == STATE_XIAOZHI_ACTIVE) {
          Serial.println("[KEY] 播报中短按 BOOT 键：打断回答，切入新提问倾听！");
          abortAudioPlayback();
          setTtsNetworkFinished(false);
          if (isWsConnected()) {
            wsSendAbort();
          }
          currentState = STATE_XIAOZHI_LISTENING;
          stateEnterTime = now;
          isVoiceRecording = false;
          silenceStartTime = 0;
          resetPreroll();
          resetVadSpeechState();
          triggerVadGuardWindow(500);
          lastAudioId = "";
          setLuluReplyText("请讲，正在听...");
          typeWriterChars = utf8CountChars(getLuluReplyText());
          renderXiaozhiScreen(UI_LISTENING_FOLLOWUP, 8, 0.0f);
        }
        break;

      case SYS_EVT_BUTTON_LONG_PRESS:
        if (screenDiagMode) {
          Serial.println("[KEY] 长按 BOOT 键：退出屏幕排查模式，恢复时钟看板");
          screenDiagMode = false;
          setBacklightBrightness(getMaxBrightness());
          currentState = STATE_STANDBY_DASHBOARD;
          targetStandbyState = STATE_STANDBY_DASHBOARD;
          lastClockUpdate = 0;
          needRedraw = true;
          break;
        }
        if (currentState == STATE_STANDBY_DASHBOARD) {
          Serial.println("[KEY] 长按 BOOT 键：时钟看板 -> 全月日历大屏");
          currentState = STATE_FULL_CALENDAR;
          targetStandbyState = STATE_FULL_CALENDAR;
          needRedraw = true;
        } else if (currentState == STATE_FULL_CALENDAR) {
          Serial.println("[KEY] 长按 BOOT 键：全月日历 -> 电脑监控副屏");
          currentState = STATE_PC_MONITOR;
          targetStandbyState = STATE_PC_MONITOR;
          needRedraw = true;
        } else if (currentState == STATE_PC_MONITOR) {
          Serial.println("[KEY] 长按 BOOT 键：电脑监控 -> 时钟看板");
          setForceNightPreview(false);
          currentState = STATE_STANDBY_DASHBOARD;
          targetStandbyState = STATE_STANDBY_DASHBOARD;
          lastClockUpdate = 0;
        }
        break;

      case SYS_EVT_BUTTON_VERY_LONG_PRESS:
      case SYS_EVT_ENTER_CONFIG_PORTAL:
        Serial.println("[KEY/WEB] 触发进入极简扫码配网模式！");
        playTone(1200, 150);
        delay(80);
        playTone(1600, 200);
        startConfigPortal();
        currentState = STATE_CONFIG_PORTAL;
        stateEnterTime = now;
        break;

      case SYS_EVT_ENTER_ACTIVATION:
        if (currentState != STATE_CONFIG_PORTAL && currentState != STATE_OTA_UPDATING) {
          currentState = STATE_ACTIVATION;
          stateEnterTime = now;
        }
        break;

      case SYS_EVT_ACTIVATED:
        Serial.println("[BOOTSTRAP] 设备已激活，进入桌面看板！");
        playConfirmChime();
        currentState = STATE_STANDBY_DASHBOARD;
        targetStandbyState = STATE_STANDBY_DASHBOARD;
        stateEnterTime = now;
        lastClockUpdate = 0;
        needRedraw = true;
        break;

      case SYS_EVT_OTA_REQUESTED:
        currentState = STATE_OTA_UPDATING;
        stateEnterTime = now;
        break;

      case SYS_EVT_REBOOT:
        scheduleSystemRestart(500);
        break;

      case SYS_EVT_VIEW_SWITCH_CALENDAR:
        Serial.println("[BUS] 事件触发：切入全月日历大屏");
        targetStandbyState = STATE_FULL_CALENDAR;
        autoCarouselPauseUntil = now + 300000;
        if (currentState == STATE_XIAOZHI_ACTIVE || currentState == STATE_XIAOZHI_THINKING) {
          pendingPcSwitch = false;
          pendingClockSwitch = false;
          pendingCalendarSwitch = true;
          Serial.println("[BUS] 对话进行中，暂存目标界面：全月日历大屏，待语音回答播报完毕后无缝呈现");
        } else {
          currentState = STATE_FULL_CALENDAR;
          stateEnterTime = now;
          needRedraw = true;
        }
        break;

      case SYS_EVT_VIEW_SWITCH_PC_MONITOR:
        Serial.println("[BUS] 事件触发：切入电脑性能监控看板");
        targetStandbyState = STATE_PC_MONITOR;
        autoCarouselPauseUntil = now + 300000;
        if (currentState == STATE_XIAOZHI_ACTIVE || currentState == STATE_XIAOZHI_THINKING) {
          pendingCalendarSwitch = false;
          pendingClockSwitch = false;
          pendingPcSwitch = true;
          Serial.println("[BUS] 对话进行中，暂存目标界面：电脑监控，待语音回答播报完毕后无缝呈现");
        } else {
          currentState = STATE_PC_MONITOR;
          stateEnterTime = now;
          needRedraw = true;
        }
        break;

      case SYS_EVT_VIEW_SWITCH_CLOCK:
        Serial.println("[BUS] 事件触发：切入待机时钟看板");
        if (currentState == STATE_CONFIG_PORTAL) {
          stopConfigPortal();
        }
        targetStandbyState = STATE_STANDBY_DASHBOARD;
        autoCarouselPauseUntil = now + 300000;
        if (currentState == STATE_XIAOZHI_ACTIVE || currentState == STATE_XIAOZHI_THINKING) {
          pendingCalendarSwitch = false;
          pendingPcSwitch = false;
          pendingClockSwitch = true;
          Serial.println("[BUS] 对话进行中，暂存目标界面：时钟看板，待语音回答播报完毕后无缝呈现");
        } else {
          currentState = STATE_STANDBY_DASHBOARD;
          stateEnterTime = now;
          lastClockUpdate = 0;
        }
        break;

      case SYS_EVT_VIEW_TOGGLE_CAROUSEL:
        autoCarousel = (evt.val < 0) ? !autoCarousel : (evt.val != 0);
        Serial.printf("[BUS] 事件触发：自动轮播已%s\n", autoCarousel ? "开启" : "关闭");
        break;

      case SYS_EVT_TASK_LIST_UPDATED:
        Serial.println("[BUS] 事件触发：日程已更新，请求重绘");
        if (currentState == STATE_FULL_CALENDAR) {
          needRedraw = true;
        } else if (currentState == STATE_STANDBY_DASHBOARD) {
          lastClockUpdate = 0;
        }
        break;

      case SYS_EVT_VOLUME_CHANGED:
        setSpeakerVolume(evt.val);
        break;

      case SYS_EVT_BRIGHTNESS_CHANGED:
        setMaxBrightness(evt.val);
        break;

      case SYS_EVT_THEME_CHANGED:
        if (evt.text[0] != '\0') {
          setPetThemeBySlug(String(evt.text), true);
        }
        if (evt.val == 0 || evt.val == 1) {
          setNightAutoTheme(evt.val == 1, true);
        }
        lastClockUpdate = 0;
        needRedraw = true;
        Serial.printf("[UI] 主题已热切换为: %s (自动深夜躺平=%s)\n",
                      getPetThemeSlug(), getNightAutoTheme() ? "开" : "关");
        break;

      case SYS_EVT_TEST_SPEAKER:
        if (evt.val == 1) {
          playTone(880.0f, 250, 1.0f);
          delay(100);
          playTone(1318.5f, 350, 1.0f);
        } else {
          playWakeChime();
          playTone(880.0f, 200, 0.8f);
          delay(50);
          playTone(1318.5f, 300, 0.8f);
        }
        resetPreroll();
        break;

      case SYS_EVT_TTS_SENTENCE_START:
      case SYS_EVT_TTS_STOP:
        needRedraw = true;
        break;

      default:
        break;
    }
  }

  // ==================== 3. 屏幕接触不良排查模式 ====================
  if (screenDiagMode) {
    static unsigned long lastDiagFrame = 0;
    static int diagColorIdx = 0;
    if (now - lastDiagFrame > 150) {
      lastDiagFrame = now;
      renderScreenDiagnosticFrame(diagColorIdx++);
    }
    return;
  }

  // ==================== 4. 主状态机调度 ====================
  if ((currentState == STATE_XIAOZHI_LISTENING ||
                currentState == STATE_XIAOZHI_THINKING || currentState == STATE_XIAOZHI_ACTIVE)) {
    updateBacklightAutoDim(now);
  }
  switch (currentState) {
    // ---------------- 4.1 待机时钟看板模式 ----------------
    case STATE_STANDBY_DASHBOARD: {
      updateBacklightAutoDim(lastActivityMs);

      if (isMicReady() && !isSpeakerActive()) {
        int32_t raw_buf[128];
        size_t bytes_read = 0;
        if (readMicRaw(raw_buf, sizeof(raw_buf), &bytes_read, 20) && bytes_read > 0) {
          int n = bytes_read / sizeof(int32_t);
          float instant_rms = 0.0f;
          VadEvent evt = processVadFrame(raw_buf, n, false, false, true, false, instant_rms);

          if (isWsConnected() && hasReachedDeadline(now, wakeCooldownUntil) && evt == VAD_EVT_WAKE_DETECTED) {
            lastActivityMs = now;
            targetStandbyState = STATE_STANDBY_DASHBOARD;
            Serial.printf("[VAD] 待机时钟检测到疑似人声唤醒 (RMS: %.1f, 底噪: %.1f, 门限: %.1f)，启动后台录音校验...\n",
                          instant_rms, getVadNoiseFloor(), getVadWakeThreshold());
            currentState = STATE_LISTENING_WAKE;
            stateEnterTime = now;
            int copied = copyPrerollToRecord(getRecordBuffer());
            setRecordedSamples(copied);
            silenceStartTime = 0;
            break;
          }
        }
      }

      static unsigned long lastPetFrame = 0;
      if (now - lastClockUpdate >= 1000) {
        lastClockUpdate = now;
        struct tm timeinfo = {};
        getLocalTimeInfo(timeinfo);
        if (autoCarousel && hasReachedDeadline(now, autoCarouselPauseUntil) &&
            getElapsedSince(stateEnterTime) > 40000 && !isNightDashboard(timeinfo)) {
          currentState = STATE_FULL_CALENDAR;
          stateEnterTime = now;
          needRedraw = true;
          break;
        }
        renderStandbyDashboard(timeinfo);
        lastPetFrame = now;
      } else if (now - lastPetFrame >= 140) {
        lastPetFrame = now;
        animatePetDashboard(false);
      }
      break;
    }

    // ---------------- 4.2 全月30天排班大屏日历 ----------------
    case STATE_FULL_CALENDAR: {
      updateBacklightAutoDim(lastActivityMs);

      if (isMicReady() && !isSpeakerActive()) {
        int32_t raw_buf[128];
        size_t bytes_read = 0;
        if (readMicRaw(raw_buf, sizeof(raw_buf), &bytes_read, 20) && bytes_read > 0) {
          int n = bytes_read / sizeof(int32_t);
          float instant_rms = 0.0f;
          VadEvent evt = processVadFrame(raw_buf, n, false, false, true, false, instant_rms);

          if (isWsConnected() && hasReachedDeadline(now, wakeCooldownUntil) && evt == VAD_EVT_WAKE_DETECTED) {
            lastActivityMs = now;
            targetStandbyState = STATE_FULL_CALENDAR;
            Serial.printf("[VAD] 日历大屏检测到疑似人声唤醒 (RMS: %.1f, 底噪: %.1f, 门限: %.1f)，启动后台录音校验...\n",
                          instant_rms, getVadNoiseFloor(), getVadWakeThreshold());
            currentState = STATE_LISTENING_WAKE;
            stateEnterTime = now;
            int copied = copyPrerollToRecord(getRecordBuffer());
            setRecordedSamples(copied);
            silenceStartTime = 0;
            break;
          }
        }
      }

      if (autoCarousel && hasReachedDeadline(now, autoCarouselPauseUntil) && (getElapsedSince(stateEnterTime) > 15000)) {
        currentState = STATE_STANDBY_DASHBOARD;
        stateEnterTime = now;
        lastClockUpdate = 0;
        Serial.println("[CAROUSEL] 自动轮播：切回时钟看板 (展示40秒)");
        break;
      }

      static unsigned long lastCalRender = 0;
      if (needRedraw || (now - lastCalRender > 5000)) {
        lastCalRender = now;
        needRedraw = false;
        renderFullMonthCalendar();
      }
      break;
    }

    // ---------------- 4.2.1 电脑硬件性能副屏模式 ----------------
    case STATE_PC_MONITOR: {
      updateBacklightAutoDim(lastActivityMs);

      if (isMicReady() && !isSpeakerActive()) {
        int32_t raw_buf[128];
        size_t bytes_read = 0;
        if (readMicRaw(raw_buf, sizeof(raw_buf), &bytes_read, 20) && bytes_read > 0) {
          int n = bytes_read / sizeof(int32_t);
          float instant_rms = 0.0f;
          VadEvent evt = processVadFrame(raw_buf, n, false, false, true, false, instant_rms);

          if (isWsConnected() && hasReachedDeadline(now, wakeCooldownUntil) && evt == VAD_EVT_WAKE_DETECTED) {
            lastActivityMs = now;
            targetStandbyState = STATE_PC_MONITOR;
            Serial.printf("[VAD] 电脑监控屏检测到疑似人声唤醒 (RMS: %.1f)，启动后台录音校验...\n", instant_rms);
            currentState = STATE_LISTENING_WAKE;
            stateEnterTime = now;
            int copied = copyPrerollToRecord(getRecordBuffer());
            setRecordedSamples(copied);
            silenceStartTime = 0;
            break;
          }
        }
      }

      static unsigned long lastPcRender = 0;
      if (needRedraw || (now - lastPcRender >= 1000)) {
        lastPcRender = now;
        needRedraw = false;
        renderPcMonitorScreen(getPcStatsSafe());
      }
      break;
    }

    // ---------------- 4.3 首次语音唤醒后台录音 ----------------
    case STATE_LISTENING_WAKE: {
      lastActivityMs = now;
      static unsigned long lastWakeFrame = 0;
      int recorded = getRecordedSamples();
      if (isMicReady() && recorded < MAX_RECORD_SAMPLES) {
        int32_t raw_buf[256];
        int16_t clean_pcm[256];
        size_t bytes_read = 0;
        if (readMicRaw(raw_buf, sizeof(raw_buf), &bytes_read, 20) && bytes_read > 0) {
          int n = bytes_read / sizeof(int32_t);
          float instant_rms = 0.0f;
          processVadFrame(raw_buf, n, false, true, false, false, instant_rms, clean_pcm);
          if (now - lastWakeFrame >= 150) {
            lastWakeFrame = now;
            animatePetDashboard(true, instant_rms);
          }

          for (int i = 0; i < n && recorded < MAX_RECORD_SAMPLES; i++) {
            appendRecordedSample(clean_pcm[i]);
            recorded++;
          }

          if (instant_rms < getVadSilenceThreshold()) {
            if (silenceStartTime == 0) silenceStartTime = millis();
          } else {
            silenceStartTime = 0;
          }
        }
      }

      recorded = getRecordedSamples();
      // 上限控制在 3.8 秒 (~120KB)，既够说完整「唤醒词+指令」，又避免 200KB 上传阻塞超时
      bool timeout = (getElapsedSince(stateEnterTime) > 3800);
      bool silence_end = (recorded >= MIC_SAMPLE_RATE / 2 &&
                          silenceStartTime > 0 && getElapsedSince(silenceStartTime) >= WAKE_END_SILENCE_MS);

      if (timeout || silence_end) {
        Serial.printf("[REC] 唤醒录音完成: %d 采样 (%.2fs, 底噪: %.1f), 开始唤醒词校验...\n",
                      recorded, (float)recorded / 16000.0f, getVadNoiseFloor());
        currentState = STATE_THINKING_WAKE;
        stateEnterTime = millis();
      }
      break;
    }

    // ---------------- 4.4 唤醒词校验 (统一经 SmartDesk 网关 WebSocket) ----------------
    case STATE_THINKING_WAKE: {
      lastActivityMs = now;
      int recorded = getRecordedSamples();
      int16_t* recBuf = getRecordBuffer();

      if (isWsConnected()) {
        static unsigned long lastWakeEnterMarker = 0;
        static unsigned long wakeSentDoneMs = 0;
        if (stateEnterTime != lastWakeEnterMarker) {
          lastWakeEnterMarker = stateEnterTime;
          Serial.printf("[WAKE] 本地网关校验唤醒词 (样本数: %d)...\n", recorded);
          if (!wsSendWakeCheck(recBuf, recorded)) {
            Serial.println("[WAKE] 上传唤醒录音失败");
            currentState = targetStandbyState;
            lastClockUpdate = 0;
            needRedraw = true;
            resetVadSpeechState();
            resetPreroll();
            break;
          }
          // 从上传完成时刻开始计算服务端 ASR 等待超时，避免 Wi-Fi 发送耗尽超时窗口！
          wakeSentDoneMs = millis();
        }

        if (currentState == STATE_THINKING_WAKE && wakeSentDoneMs > 0 && (millis() - wakeSentDoneMs) > 5500) {
          Serial.printf("[WAKE] 本地网关校验超时 (5.5s)，返回%s。\n", getSystemStateName(targetStandbyState));
          currentState = targetStandbyState;
          if (currentState == STATE_FULL_CALENDAR || currentState == STATE_PC_MONITOR) {
            needRedraw = true;
          }
          lastClockUpdate = 0;
          wakeCooldownUntil = millis() + 1500;
          triggerVadGuardWindow(300);
          resetVadSpeechState();
          resetPreroll();
        }
        break;
      }

      // 服务端尚未连接时静默回到待机界面（不阻塞、不报错）
      currentState = targetStandbyState;
      needRedraw = true;
      lastClockUpdate = 0;
      wakeCooldownUntil = now + 2000;
      resetVadSpeechState();
      resetPreroll();
      break;
    }

    // ---------------- 4.5 小智对话统一倾听 (8秒~16秒多轮倒计时窗口，边录边推) ----------------
    case STATE_XIAOZHI_LISTENING: {
      lastActivityMs = now;
      int replyChars = utf8CountChars(getLuluReplyText());
      int totalPages = 1;
      if (replyChars > 45) {
        totalPages = max(1, (replyChars + 79) / 80);
      }
      int listenWindowSec = constrain(totalPages * 4, 8, 16);
      int elapsedSec = getElapsedSince(stateEnterTime) / 1000;
      int remainingSec = max(0, listenWindowSec - elapsedSec);

      static int16_t live_stream_chunk[960];
      static int live_stream_samples = 0;

      float instant_rms = 0.0f;
      if (isMicReady()) {
        // 连续排空 I2S RX DMA 中已就绪的采样帧（单轮最多 4 帧），彻底杜绝绘屏间隙丢音！
        for (int burst = 0; burst < 4; burst++) {
          int32_t raw_buf[256];
          int16_t clean_pcm[256];
          size_t bytes_read = 0;
          TickType_t waitT = (burst == 0) ? pdMS_TO_TICKS(16) : 0;
          if (!readMicRaw(raw_buf, sizeof(raw_buf), &bytes_read, waitT) || bytes_read == 0) {
            break;
          }
          int n = bytes_read / sizeof(int32_t);
          VadEvent evt = processVadFrame(raw_buf, n, true, isVoiceRecording, false, false, instant_rms, clean_pcm);

          if (isVoiceRecording) {
            int recorded = getRecordedSamples();
            for (int i = 0; i < n && recorded < MAX_RECORD_SAMPLES; i++) {
              int16_t s16 = clean_pcm[i];
              appendRecordedSample(s16);
              recorded++;
              if (isWsConnected()) {
                live_stream_chunk[live_stream_samples++] = s16;
                if (live_stream_samples >= 960) {
                  wsSendAudioChunk(live_stream_chunk, 960);
                  live_stream_samples = 0;
                }
              }
            }
          }

          if (!isVoiceRecording) {
            if (evt == VAD_EVT_SPEECH_START) {
              setCurrentUserQuery("");
              isVoiceRecording = true;
              recordingStartTime = millis();
              silenceStartTime = 0;
              live_stream_samples = 0;

              int copied = copyPrerollToRecord(getRecordBuffer());
              setRecordedSamples(copied);
              Serial.printf("[VAD] 听到用户发声 (RMS: %.1f, 底噪: %.1f, 门限: %.1f)！预录 %d 采样，开启边录边推...\n",
                            instant_rms, getVadNoiseFloor(), getVadSpeechStartThreshold(), copied);
              setLuluReplyText("正在听...");
              typeWriterChars = utf8CountChars(getLuluReplyText());
              renderXiaozhiScreen(UI_LISTENING_FOLLOWUP, 0, instant_rms);

              if (isWsConnected()) {
                wsSendListenStart();
                size_t prerollBytes = (size_t)copied * sizeof(int16_t);
                size_t off = 0;
                const char* rawPtr = (const char*)getRecordBuffer();
                while (off < prerollBytes) {
                  size_t chunk = min((size_t)1920, prerollBytes - off);
                  wsSendAudioBytes(rawPtr + off, chunk);
                  off += chunk;
                }
              }
              break;
            }
          } else {
            unsigned long curMs = millis();
            if (evt == VAD_EVT_SPEECH_END) {
              if (silenceStartTime == 0) silenceStartTime = curMs - 380;
            } else if (instant_rms < getVadSilenceThreshold()) {
              if (silenceStartTime == 0) silenceStartTime = curMs;
            } else {
              silenceStartTime = 0;
            }
          }
        }

        if (isVoiceRecording) {
          static unsigned long lastRecUi = 0;
          unsigned long curMs = millis();
          if (needRedraw || (curMs - lastRecUi >= 180)) {
            needRedraw = false;
            lastRecUi = curMs;
            renderXiaozhiScreen(UI_LISTENING_FOLLOWUP, 0, instant_rms);
          }
        }
      }

      if (isVoiceRecording) {
        int recorded = getRecordedSamples();
        unsigned long recElapsed = getElapsedSince(recordingStartTime);
        bool silence_end = (recorded >= MIC_SAMPLE_RATE / 2 &&
                            silenceStartTime > 0 && getElapsedSince(silenceStartTime) >= CHAT_END_SILENCE_MS);
        bool timeout = (recElapsed > 8000);

        if (silence_end || timeout) {
          Serial.printf("[REC] 推流完毕: %d 采样 (%.2fs, 实时 %.2fs, 原因=%s)\n",
                        recorded, (float)recorded / 16000.0f, recElapsed / 1000.0f,
                        timeout ? "timeout" : "silence");
          isVoiceRecording = false;
          currentState = STATE_XIAOZHI_THINKING;
          stateEnterTime = millis();
          setLuluReplyText("...");
          typeWriterChars = 3;
          renderXiaozhiScreen(UI_THINKING_FOLLOWUP, 0, 0.0f);

          if (isWsConnected()) {
            if (live_stream_samples > 0) {
              wsSendAudioChunk(live_stream_chunk, live_stream_samples);
              live_stream_samples = 0;
            }
            wsSendListenStop();
          }
          break;
        }
      } else {
        static unsigned long lastContUi = 0;
        if (needRedraw || (now - lastContUi >= 150)) {
          needRedraw = false;
          lastContUi = now;
          renderXiaozhiScreen(UI_CONTINUOUS, remainingSec, instant_rms);
        }

        if (elapsedSec >= listenWindowSec) {
          Serial.printf("[TIMEOUT] %d秒无声，退出对话，返回%s。\n",
                        listenWindowSec,
                        targetStandbyState == STATE_FULL_CALENDAR ? "全月日历大屏" :
                        (targetStandbyState == STATE_PC_MONITOR ? "电脑监控副屏" : "待机时钟看板"));
          setCurrentUserQuery("");
          chatHistory.clear();
          currentState = targetStandbyState;
          if (currentState == STATE_FULL_CALENDAR || currentState == STATE_PC_MONITOR) {
            needRedraw = true;
          }
          lastClockUpdate = 0;
          wakeCooldownUntil = now + 2500;
          triggerVadGuardWindow(600);
          resetVadSpeechState();
          resetPreroll();
          break;
        }
      }
      break;
    }

    // ---------------- 4.6 小智思考中 ----------------
    case STATE_XIAOZHI_THINKING: {
      lastActivityMs = now;
      static unsigned long lastThinkUi = 0;
      if (needRedraw || (now - lastThinkUi >= 120)) {
        needRedraw = false;
        lastThinkUi = now;
        renderXiaozhiScreen(UI_THINKING_FOLLOWUP, 0, 0.0f);
      }

      if (isWsConnected()) {
        if (getElapsedSince(stateEnterTime) > 45000) {
          Serial.println("[WS TIMEOUT] 网关响应超时，返回时钟看板");
          setLuluReplyText("服务端响应超时，请稍后再试~");
          typeWriterChars = utf8CountChars(getLuluReplyText());
          currentState = STATE_XIAOZHI_ACTIVE;
          stateEnterTime = millis();
        }
      } else {
        setLuluReplyText("尚未连接到 SmartDesk 服务端，请检查控制台。");
        typeWriterChars = utf8CountChars(getLuluReplyText());
        renderXiaozhiScreen(UI_TALKING, 0, 0.0f);
        playTone(400.0f, 150, 0.35f);
        currentState = STATE_XIAOZHI_ACTIVE;
        stateEnterTime = millis();
      }
      break;
    }

    // ---------------- 4.7 小智回答播放中与插话打断 (Barge-in) ----------------
    case STATE_XIAOZHI_ACTIVE: {
      lastActivityMs = now;
      static unsigned long lastActiveUi = 0;
      static unsigned long lastCharStep = 0;

      int totalChars = utf8CountChars(getLuluReplyText());
      if (typeWriterChars < totalChars && (now - lastCharStep >= 50)) {
        lastCharStep = now;
        typeWriterChars++;
      }

      if (needRedraw || (now - lastActiveUi >= 120)) {
        needRedraw = false;
        lastActiveUi = now;
        renderXiaozhiScreen(UI_TALKING, 0, liveVoiceRms);
        liveVoiceRms *= 0.75f;
      }

      // 4.7.1 智能人声插话打断 (Software Voice Barge-In)
      // 仅在扬声器完全静音超过 900ms 且播放缓冲已排空时，使用去直流滤波后的高门限检测真实插话，
      // 彻底杜绝 INMP441 直流偏置或句间停顿误触发打断、拦腰截断 AI 语音回答！
      static unsigned long lastActiveSessionStamp = 0;
      static int pauseBargeInHits = 0;
      if (lastActiveSessionStamp != stateEnterTime) {
        lastActiveSessionStamp = stateEnterTime;
        pauseBargeInHits = 0;
      }
      if (isMicReady() && !isSpeakerActive() && getAudioStreamAvailable() == 0 &&
          (getElapsedSince(stateEnterTime) > 1200) && (getElapsedSince(getLastSpeakerActiveMs()) > 900)) {
        int32_t raw_mic[128];
        size_t b_read = 0;
        if (readMicRaw(raw_mic, sizeof(raw_mic), &b_read, 5) && b_read > 0) {
          int n_mic = b_read / sizeof(int32_t);
          float instant_mic_rms = filterMicRawToPcm16(raw_mic, nullptr, n_mic);
          float bargeThresh = max(getVadNoiseFloor() * 4.5f, 650.0f);

          if (instant_mic_rms > bargeThresh) {
            pauseBargeInHits++;
            if (pauseBargeInHits >= 5) {
              pauseBargeInHits = 0;
              Serial.printf("[BARGE-IN] ⚡ 检测到停顿间隙人声插话 (Mic RMS: %.1f > %.1f)！截断播报...\n",
                            instant_mic_rms, bargeThresh);
              abortAudioPlayback();
              setTtsNetworkFinished(false);
              if (isWsConnected()) {
                wsSendAbort();
              }
              currentState = STATE_XIAOZHI_LISTENING;
              stateEnterTime = now;
              isVoiceRecording = false;
              silenceStartTime = 0;
              resetPreroll();
              resetVadSpeechState();
              triggerVadGuardWindow(400);
              lastAudioId = "";
              setLuluReplyText("请讲，正在听...");
              typeWriterChars = utf8CountChars(getLuluReplyText());
              renderXiaozhiScreen(UI_LISTENING_FOLLOWUP, 8, 0.0f);
              break;
            }
          } else {
            if (pauseBargeInHits > 0) pauseBargeInHits--;
          }
        }
      } else {
        pauseBargeInHits = 0;
      }

      // 网关发完音频、软件缓冲和 I2S DMA 均播放完毕后，再开启下一轮录音。
      if (isWsConnected()) {
        if (isTtsNetworkFinished() && isAudioStreamDrained()) {
          Serial.println("[XIAOZHI] 语音完整播报结束，启动消隐保护...");
          setTtsNetworkFinished(false);
          triggerVadGuardWindow(180);
          resetPreroll();
          resetVadSpeechState();
          setAiEmotion("normal");
          wakeCooldownUntil = now + 2500;

          // 仅当用户或大模型明确下达了切屏指令时，才在回答播报完切入目标大屏！
          if (pendingCalendarSwitch) {
            pendingCalendarSwitch = false;
            currentState = STATE_FULL_CALENDAR;
            targetStandbyState = STATE_FULL_CALENDAR;
            needRedraw = true;
            Serial.println("[AI -> CALENDAR] 语音指令完成，展开全月日历大屏！");
            break;
          }
          if (pendingPcSwitch) {
            pendingPcSwitch = false;
            currentState = STATE_PC_MONITOR;
            targetStandbyState = STATE_PC_MONITOR;
            needRedraw = true;
            Serial.println("[AI -> PC_MONITOR] 语音指令完成，切入电脑硬件监控副屏！");
            break;
          }
          if (pendingClockSwitch) {
            pendingClockSwitch = false;
            currentState = STATE_STANDBY_DASHBOARD;
            targetStandbyState = STATE_STANDBY_DASHBOARD;
            lastClockUpdate = 0;
            Serial.println("[AI -> CLOCK] 语音指令完成，切回待机时钟看板！");
            break;
          }

          // 正常对话播报完毕：保持在聊天页面，无缝切入多轮倾听窗口！
          currentState = STATE_XIAOZHI_LISTENING;
          stateEnterTime = millis();
          isVoiceRecording = false;
          recordingStartTime = 0;
          silenceStartTime = 0;
          lastAudioId = "";
          // 确保打字机字符完全就绪，保持 AI 完整答复文字在屏幕上，供用户继续阅读
          typeWriterChars = utf8CountChars(getLuluReplyText());
          renderXiaozhiScreen(UI_CONTINUOUS, 8, 0.0f);
          postSystemEvent(SYS_EVT_TTS_STOP);
          break;
        }

        // 60 秒播报超时兜底保护
        if (getElapsedSince(stateEnterTime) > 60000) {
          Serial.println("[XIAOZHI] 播报超时 (60s)，退出对话返回时钟看板");
          stopStreamingAudio();
          setTtsNetworkFinished(false);
          triggerVadGuardWindow(300);
          resetPreroll();
          resetVadSpeechState();
          currentState = STATE_STANDBY_DASHBOARD;
          lastClockUpdate = 0;
          break;
        }
        delay(5);
        break;
      }

      // 离线单机模式 (智谱直连) 下的播报完成判断
      if (getElapsedSince(stateEnterTime) > 800 && !isSpeakerActive()) {
        Serial.println("[XIAOZHI] 离线播报完毕，进入下一轮倾听窗口 (8s)...");
        stopStreamingAudio();
        triggerVadGuardWindow(350);
        resetPreroll();
        resetVadSpeechState();
        currentState = STATE_XIAOZHI_LISTENING;
        stateEnterTime = now;
        isVoiceRecording = false;
        recordingStartTime = 0;
        silenceStartTime = 0;
        lastAudioId = "";
        typeWriterChars = utf8CountChars(getLuluReplyText());
        renderXiaozhiScreen(UI_CONTINUOUS, 8, 0.0f);
      }
      delay(20);
      break;
    }

    case STATE_CONFIG_PORTAL: {
      static unsigned long lastPortalRender = 0;
      static int portalAnimFrame = 0;
      if (now - lastPortalRender > 150) {
        lastPortalRender = now;
        renderWifiConfigScreen(getApSsid(), getApPassword(), getApIp(), portalAnimFrame++);
      }
      delay(10);
      break;
    }

    case STATE_ACTIVATION: {
      lastActivityMs = now;
      static unsigned long lastActRender = 0;
      static int actAnimFrame = 0;
      if (now - lastActRender > 200) {
        lastActRender = now;
        ActivationUiState ui = getActivationUiState();
        renderActivationScreen(ui.code, ui.consoleUrl, ui.activateUrl, ui.statusText, ui.serverFound, actAnimFrame++);
      }
      delay(10);
      break;
    }

    case STATE_OTA_UPDATING: {
      lastActivityMs = now;
      static unsigned long lastOtaRender = 0;
      if (now - lastOtaRender > 120) {
        lastOtaRender = now;
        OtaUiState ui = getOtaUiState();
        renderOtaProgressScreen(ui.version, ui.percent, ui.statusText);
      }
      delay(10);
      break;
    }
  }

  delay(2);
}
