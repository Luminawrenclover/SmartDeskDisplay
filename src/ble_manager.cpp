#include "ble_manager.h"
#include <BLEDevice.h>
#include <BLEUtils.h>
#include <BLEServer.h>
#include <BLEHIDDevice.h>
#include <BLESecurity.h>

#define REPORT_ID_KEYBOARD 0x01
#define REPORT_ID_CONSUMER 0x02
#define REPORT_ID_MOUSE 0x03
#define MOUSE_BUTTON_LEFT 0x01
#define MOUSE_BUTTON_RIGHT 0x02
#define MOUSE_BUTTON_MIDDLE 0x04

static const uint8_t hidReportDescriptor[] = {
  // ── 1. 标准键盘 (Report ID 1) ──
  0x05, 0x01,          // USAGE_PAGE (Generic Desktop)
  0x09, 0x06,          // USAGE (Keyboard)
  0xA1, 0x01,          // COLLECTION (Application)
  0x85, REPORT_ID_KEYBOARD, //   REPORT_ID (1)
  0x05, 0x07,          //   USAGE_PAGE (Keyboard/Keypad)
  0x19, 0xE0,          //   USAGE_MINIMUM (Keyboard LeftControl)
  0x29, 0xE7,          //   USAGE_MAXIMUM (Keyboard Right GUI)
  0x15, 0x00,          //   LOGICAL_MINIMUM (0)
  0x25, 0x01,          //   LOGICAL_MAXIMUM (1)
  0x75, 0x01,          //   REPORT_SIZE (1)
  0x95, 0x08,          //   REPORT_COUNT (8)
  0x81, 0x02,          //   INPUT (Data,Var,Abs) - Modifier byte
  0x95, 0x01,          //   REPORT_COUNT (1)
  0x75, 0x08,          //   REPORT_SIZE (8)
  0x81, 0x01,          //   INPUT (Cnst,Ary,Abs) - Reserved byte
  // LED 状态输出报告 (iOS 连接枚举必需)
  0x95, 0x05,          //   REPORT_COUNT (5)
  0x75, 0x01,          //   REPORT_SIZE (1)
  0x05, 0x08,          //   USAGE_PAGE (LEDs)
  0x19, 0x01,          //   USAGE_MINIMUM (0x01)
  0x29, 0x05,          //   USAGE_MAXIMUM (0x05)
  0x91, 0x02,          //   OUTPUT (Data,Var,Abs)
  0x95, 0x01,          //   REPORT_COUNT (1)
  0x75, 0x03,          //   REPORT_SIZE (3)
  0x91, 0x01,          //   OUTPUT (Cnst,Ary,Abs)
  // 按键键值 (6键无冲)
  0x95, 0x06,          //   REPORT_COUNT (6)
  0x75, 0x08,          //   REPORT_SIZE (8)
  0x15, 0x00,          //   LOGICAL_MINIMUM (0)
  0x25, 0x65,          //   LOGICAL_MAXIMUM (101)
  0x05, 0x07,          //   USAGE_PAGE (Keyboard/Keypad)
  0x19, 0x00,          //   USAGE_MINIMUM (0)
  0x29, 0x65,          //   USAGE_MAXIMUM (101)
  0x81, 0x00,          //   INPUT (Data,Ary,Abs)
  0xC0,                // END_COLLECTION

  // ── 2. 多媒体与系统控制 Consumer Control (Report ID 2) ──
  0x05, 0x0C,          // USAGE_PAGE (Consumer)
  0x09, 0x01,          // USAGE (Consumer Control)
  0xA1, 0x01,          // COLLECTION (Application)
  0x85, REPORT_ID_CONSUMER, //   REPORT_ID (2)
  0x05, 0x0C,          //   USAGE_PAGE (Consumer)
  0x15, 0x00,          //   LOGICAL_MINIMUM (0)
  0x25, 0x01,          //   LOGICAL_MAXIMUM (1)
  0x75, 0x01,          //   REPORT_SIZE (1)
  0x95, 0x10,          //   REPORT_COUNT (16)
  0x09, 0xB5,          //   USAGE (Scan Next Track)     ; bit 0
  0x09, 0xB6,          //   USAGE (Scan Previous Track) ; bit 1
  0x09, 0xB7,          //   USAGE (Stop)                ; bit 2
  0x09, 0xCD,          //   USAGE (Play/Pause)          ; bit 3
  0x09, 0xE2,          //   USAGE (Mute)                ; bit 4
  0x09, 0xE9,          //   USAGE (Volume Up)           ; bit 5
  0x09, 0xEA,          //   USAGE (Volume Down)         ; bit 6
  0x0A, 0x23, 0x02,    //   USAGE (WWW Home / iOS Home) ; bit 7
  0x0A, 0x94, 0x01,    //   USAGE (My Computer)         ; bit 8
  0x0A, 0x92, 0x01,    //   USAGE (Calculator)          ; bit 9
  0x0A, 0x2A, 0x02,    //   USAGE (WWW Fav)             ; bit 10
  0x0A, 0x21, 0x02,    //   USAGE (WWW Search/Spotlight); bit 11
  0x0A, 0x26, 0x02,    //   USAGE (WWW Stop)            ; bit 12
  0x0A, 0x24, 0x02,    //   USAGE (WWW Back)            ; bit 13
  0x0A, 0x83, 0x01,    //   USAGE (Media Sel)           ; bit 14
  0x0A, 0x8A, 0x01,    //   USAGE (Mail)                ; bit 15
  0x81, 0x02,          //   INPUT (Data,Var,Abs)
  0xC0,                // END_COLLECTION

  // ── 3. 标准相对鼠标 (Report ID 3) ──
  0x05, 0x01,          // USAGE_PAGE (Generic Desktop)
  0x09, 0x02,          // USAGE (Mouse)
  0xA1, 0x01,          // COLLECTION (Application)
  0x85, REPORT_ID_MOUSE, // REPORT_ID (3)
  0x09, 0x01,          // USAGE (Pointer)
  0xA1, 0x00,          // COLLECTION (Physical)
  0x05, 0x09,          // USAGE_PAGE (Button)
  0x19, 0x01,          // USAGE_MINIMUM (Button 1)
  0x29, 0x03,          // USAGE_MAXIMUM (Button 3)
  0x15, 0x00,          // LOGICAL_MINIMUM (0)
  0x25, 0x01,          // LOGICAL_MAXIMUM (1)
  0x95, 0x03,          // REPORT_COUNT (3)
  0x75, 0x01,          // REPORT_SIZE (1)
  0x81, 0x02,          // INPUT (Data,Var,Abs)
  0x95, 0x01,          // REPORT_COUNT (1)
  0x75, 0x05,          // REPORT_SIZE (5)
  0x81, 0x01,          // INPUT (Cnst,Ary,Abs) - Button padding
  0x05, 0x01,          // USAGE_PAGE (Generic Desktop)
  0x09, 0x30,          // USAGE (X)
  0x09, 0x31,          // USAGE (Y)
  0x09, 0x38,          // USAGE (Wheel)
  0x15, 0x81,          // LOGICAL_MINIMUM (-127)
  0x25, 0x7F,          // LOGICAL_MAXIMUM (127)
  0x75, 0x08,          // REPORT_SIZE (8)
  0x95, 0x03,          // REPORT_COUNT (3)
  0x81, 0x06,          // INPUT (Data,Var,Rel)
  0xC0,                // END_COLLECTION (Physical)
  0xC0                 // END_COLLECTION (Application)
};

static BLEHIDDevice* hidDevice = nullptr;
static BLECharacteristic* inputKeyboard = nullptr;
static BLECharacteristic* outputKeyboard = nullptr;
static BLECharacteristic* inputConsumer = nullptr;
static BLECharacteristic* inputMouse = nullptr;
static bool bleConnected = false;

static volatile int kbSubscribed = 1;
static volatile int consumerSubscribed = 0;
static volatile int mouseSubscribed = 0;
static volatile bool bleEncrypted = false;
static volatile bool bleBonded = false;
static volatile uint16_t currentBleConnHandle = 0;
static SemaphoreHandle_t bleReportMutex = NULL;

class BleServerCallbacks : public BLEServerCallbacks {
  void onConnect(BLEServer* pServer) override {
    bleConnected = true;
    kbSubscribed = 1;
    consumerSubscribed = 0;
    mouseSubscribed = 0;
    Serial.println("\n[BLE HID] 📱 iPhone 蓝牙已连接成功 (Generic onConnect)！");
  }

#if defined(CONFIG_NIMBLE_ENABLED)
  void onConnect(BLEServer* pServer, ble_gap_conn_desc *desc) override {
    bleConnected = true;
    currentBleConnHandle = desc->conn_handle;
    kbSubscribed = 1;
    consumerSubscribed = 0;
    mouseSubscribed = 0;
    if (desc->sec_state.bonded) {
      bleBonded = true;
      bleEncrypted = desc->sec_state.encrypted;
    }
    Serial.printf("\n[BLE HID] 📱 iPhone 蓝牙已连接 (NimBLE conn_handle=%u, bonded=%d)！\n", desc->conn_handle, desc->sec_state.bonded);
    int rc = 0;
    BLESecurity::startSecurity(desc->conn_handle, &rc);
    Serial.printf("[BLE HID] 🔐 启动安全加密配对请求: rc=%d\n", rc);
  }

  void onDisconnect(BLEServer* pServer, ble_gap_conn_desc *desc) override {
    bleConnected = false;
    bleEncrypted = false;
    bleBonded = false;
    currentBleConnHandle = 0;
    kbSubscribed = 0;
    consumerSubscribed = 0;
    mouseSubscribed = 0;
    Serial.println("\n[BLE HID] ⚠️ iPhone 蓝牙已断开 (NimBLE desc)，重新广播中...");
    BLEDevice::startAdvertising();
  }
#endif

  void onDisconnect(BLEServer* pServer) override {
    bleConnected = false;
    bleEncrypted = false;
    bleBonded = false;
    currentBleConnHandle = 0;
    kbSubscribed = 0;
    consumerSubscribed = 0;
    mouseSubscribed = 0;
    Serial.println("\n[BLE HID] ⚠️ iPhone 蓝牙已断开，重新广播中...");
    BLEDevice::startAdvertising();
  }
};

class BleSecurityCallbacks : public BLESecurityCallbacks {
  bool onSecurityRequest() override {
    Serial.println("[BLE HID] 收到对端安全配对请求 (允许)");
    return true;
  }
#if defined(CONFIG_BLUEDROID_ENABLED)
  void onAuthenticationComplete(esp_ble_auth_cmpl_t auth_cmpl) override {
    if (auth_cmpl.success) {
      bleConnected = true;
      bleEncrypted = true;
      bleBonded = true;
      kbSubscribed = 1;
      consumerSubscribed = 1;
      Serial.println("[BLE HID] 🎉 配对加密绑定成功 (Bluedroid)!");
    } else {
      Serial.printf("[BLE HID] ❌ 配对失败: %d\n", auth_cmpl.fail_reason);
    }
  }
#elif defined(CONFIG_NIMBLE_ENABLED)
  void onAuthenticationComplete(ble_gap_conn_desc *desc) override {
    if (desc->sec_state.encrypted) {
      bleConnected = true;
      bleEncrypted = desc->sec_state.encrypted;
      bleBonded = desc->sec_state.bonded;
      kbSubscribed = 1;
      consumerSubscribed = 1;
      Serial.printf("[BLE HID] 🎉 iPhone 配对成功！已加密绑定 (encrypted=%d, bonded=%d, authenticated=%d)\n",
                    desc->sec_state.encrypted, desc->sec_state.bonded, desc->sec_state.authenticated);
    } else {
      Serial.println("[BLE HID] ⚠️ 配对完成但未加密");
    }
  }
  void onAuthenticationComplete(ble_gap_conn_desc *desc, int status) override {
    if (status == 0 && desc && desc->sec_state.encrypted) {
      bleConnected = true;
      bleEncrypted = desc->sec_state.encrypted;
      bleBonded = desc->sec_state.bonded;
      kbSubscribed = 1;
      consumerSubscribed = 1;
      Serial.printf("[BLE HID] 🎉 iPhone 配对成功！已加密绑定 (status=0, encrypted=%d, bonded=%d)\n",
                    desc->sec_state.encrypted, desc->sec_state.bonded);
    } else {
      Serial.printf("[BLE HID] ⚠️ 配对状态返回: status=%d, encrypted=%d\n", status, desc ? desc->sec_state.encrypted : -1);
    }
  }
#endif
  uint32_t onPassKeyRequest() override { return 0; }
  void onPassKeyNotify(uint32_t pass_key) override {}
  bool onConfirmPIN(uint32_t pass_key) override { return true; }
};

class KeyboardReportCallbacks : public BLECharacteristicCallbacks {
  void onSubscribe(BLECharacteristic *pCharacteristic, ble_gap_conn_desc *desc, uint16_t subValue) override {
    Serial.printf("[BLE HID] 🔔 键盘特征收到订阅: subValue=%d (1=Notify)\n", subValue);
    kbSubscribed = subValue;
  }
  void onStatus(BLECharacteristic *pCharacteristic, Status s, uint32_t code) override {
    const char* sStr = (s == SUCCESS_NOTIFY) ? "SUCCESS_NOTIFY" :
                       (s == SUCCESS_INDICATE) ? "SUCCESS_INDICATE" :
                       (s == ERROR_NO_CLIENT) ? "ERROR_NO_CLIENT" :
                       (s == ERROR_NO_SUBSCRIBER) ? "ERROR_NO_SUBSCRIBER" : "OTHER";
    Serial.printf("[BLE HID] 键盘发送状态: %s (status=%d, code=%lu)\n", sStr, (int)s, (unsigned long)code);
  }
};

class ConsumerReportCallbacks : public BLECharacteristicCallbacks {
  void onSubscribe(BLECharacteristic *pCharacteristic, ble_gap_conn_desc *desc, uint16_t subValue) override {
    Serial.printf("[BLE HID] 🔔 媒体特征收到订阅: subValue=%d (1=Notify)\n", subValue);
    consumerSubscribed = subValue;
  }
  void onStatus(BLECharacteristic *pCharacteristic, Status s, uint32_t code) override {
    const char* sStr = (s == SUCCESS_NOTIFY) ? "SUCCESS_NOTIFY" :
                       (s == SUCCESS_INDICATE) ? "SUCCESS_INDICATE" :
                       (s == ERROR_NO_CLIENT) ? "ERROR_NO_CLIENT" :
                       (s == ERROR_NO_SUBSCRIBER) ? "ERROR_NO_SUBSCRIBER" : "OTHER";
    Serial.printf("[BLE HID] 媒体发送状态: %s (status=%d, code=%lu)\n", sStr, (int)s, (unsigned long)code);
  }
};

class MouseReportCallbacks : public BLECharacteristicCallbacks {
  void onSubscribe(BLECharacteristic *pCharacteristic, ble_gap_conn_desc *desc, uint16_t subValue) override {
    Serial.printf("[BLE HID] 🖱️ 鼠标特征收到订阅: subValue=%d (1=Notify)\n", subValue);
    mouseSubscribed = subValue;
  }
  void onStatus(BLECharacteristic *pCharacteristic, Status s, uint32_t code) override {
    const char* sStr = (s == SUCCESS_NOTIFY) ? "SUCCESS_NOTIFY" :
                       (s == SUCCESS_INDICATE) ? "SUCCESS_INDICATE" :
                       (s == ERROR_NO_CLIENT) ? "ERROR_NO_CLIENT" :
                       (s == ERROR_NO_SUBSCRIBER) ? "ERROR_NO_SUBSCRIBER" : "OTHER";
    Serial.printf("[BLE HID] 鼠标发送状态: %s (status=%d, code=%lu)\n", sStr, (int)s, (unsigned long)code);
  }
};

bool isIphoneConnected() {
  if (bleConnected) return true;
  if (hidDevice && hidDevice->hidService() && hidDevice->hidService()->getServer()) {
    if (hidDevice->hidService()->getServer()->getConnectedCount() > 0) {
      bleConnected = true;
      return true;
    }
  }
  return false;
}

void ble_send_key(uint8_t keycode, uint8_t modifier, uint32_t press_ms) {
  if (!inputKeyboard || !isIphoneConnected()) return;
  if (bleReportMutex && xSemaphoreTake(bleReportMutex, pdMS_TO_TICKS(500)) != pdTRUE) return;
  uint8_t report[8] = {modifier, 0, keycode, 0, 0, 0, 0, 0};
  inputKeyboard->setValue(report, sizeof(report));
  inputKeyboard->notify();
  vTaskDelay(pdMS_TO_TICKS(press_ms));
  uint8_t release[8] = {0};
  inputKeyboard->setValue(release, sizeof(release));
  inputKeyboard->notify();
  vTaskDelay(pdMS_TO_TICKS(30));
  if (bleReportMutex) xSemaphoreGive(bleReportMutex);
}

void ble_type_char(char c) {
  uint8_t keycode = 0;
  uint8_t mod = 0;
  if (c >= 'a' && c <= 'z') {
    keycode = 0x04 + (c - 'a');
  } else if (c >= 'A' && c <= 'Z') {
    keycode = 0x04 + (c - 'A');
    mod = 0x02; // Shift
  } else if (c >= '1' && c <= '9') {
    keycode = 0x1E + (c - '1');
  } else if (c == '0') {
    keycode = 0x27;
  } else if (c == ' ') {
    keycode = 0x2C;
  } else if (c == '\t') {
    keycode = 0x2B;
  } else if (c == '\n' || c == '\r') {
    keycode = 0x28;
  } else {
    const char* plain = "-=[]\\;'/`,.";
    const char* shifted = "_+{}|:\"?~<>";
    const uint8_t codes[] = {0x2D, 0x2E, 0x2F, 0x30, 0x31, 0x33, 0x34, 0x38, 0x35, 0x36, 0x37};
    for (size_t i = 0; plain[i]; ++i) {
      if (c == plain[i] || c == shifted[i]) {
        keycode = codes[i];
        mod = c == shifted[i] ? 0x02 : 0;
        break;
      }
    }
    const char* numberSymbols = "!@#$%^&*()";
    for (size_t i = 0; numberSymbols[i]; ++i) {
      if (c == numberSymbols[i]) {
        keycode = i == 9 ? 0x27 : 0x1E + i;
        mod = 0x02;
        break;
      }
    }
  }
  if (keycode > 0) {
    ble_send_key(keycode, mod, 35);
  }
}

void ble_type_string(const char* str) {
  while (*str) {
    ble_type_char(*str++);
  }
}

void ble_send_consumer(uint16_t mask, uint32_t press_ms) {
  if (!inputConsumer || !isIphoneConnected()) return;
  if (bleReportMutex && xSemaphoreTake(bleReportMutex, pdMS_TO_TICKS(500)) != pdTRUE) return;
  uint8_t report[2] = {(uint8_t)(mask & 0xFF), (uint8_t)((mask >> 8) & 0xFF)};
  inputConsumer->setValue(report, sizeof(report));
  inputConsumer->notify();
  vTaskDelay(pdMS_TO_TICKS(press_ms));
  uint8_t release[2] = {0, 0};
  inputConsumer->setValue(release, sizeof(release));
  inputConsumer->notify();
  vTaskDelay(pdMS_TO_TICKS(30));
  if (bleReportMutex) xSemaphoreGive(bleReportMutex);
}

static int8_t clampMouseDelta(int value) {
  if (value > 127) return 127;
  if (value < -127) return -127;
  return (int8_t)value;
}

static bool sendMouseReportLocked(uint8_t buttons, int dx, int dy, int wheel) {
  if (!inputMouse) return false;
  uint8_t report[4] = {
    buttons,
    (uint8_t)clampMouseDelta(dx),
    (uint8_t)clampMouseDelta(dy),
    (uint8_t)clampMouseDelta(wheel)
  };
  inputMouse->setValue(report, sizeof(report));
  inputMouse->notify();
  return true;
}

bool ble_move_mouse(int dx, int dy, int wheel) {
  if (!inputMouse || !isIphoneConnected()) return false;
  if (bleReportMutex && xSemaphoreTake(bleReportMutex, pdMS_TO_TICKS(1500)) != pdTRUE) return false;

  // 归零大行程 (|dx|>=1500 或 |dy|>=1500) 用最大步长 127 快速拉至屏幕左上角；
  // 精确定位行程用恒定小步长 20 (10ms/步)，消除 iOS 鼠标非线性加速度畸变，确保全屏坐标线性一致。
  const bool isHomingSweep = (abs(dx) >= 1500 || abs(dy) >= 1500);
  const int maxStep = isHomingSweep ? 127 : 20;
  const uint32_t stepDelayMs = isHomingSweep ? 10 : 10;

  bool sent = false;
  while (dx != 0 || dy != 0 || wheel != 0) {
    int stepX = dx > 0 ? min(dx, maxStep) : max(dx, -maxStep);
    int stepY = dy > 0 ? min(dy, maxStep) : max(dy, -maxStep);
    int stepW = wheel > 0 ? min(wheel, 127) : max(wheel, -127);
    sent = sendMouseReportLocked(0, stepX, stepY, stepW) || sent;
    dx -= stepX;
    dy -= stepY;
    wheel -= stepW;
    vTaskDelay(pdMS_TO_TICKS(stepDelayMs));
  }

  // 始终发一个零位移报告，确保主机完成最后一次坐标更新。
  sent = sendMouseReportLocked(0, 0, 0, 0) || sent;
  vTaskDelay(pdMS_TO_TICKS(10));
  if (bleReportMutex) xSemaphoreGive(bleReportMutex);
  return sent;
}

bool ble_scroll_mouse(int wheel) {
  if (wheel == 0) return true;
  return ble_move_mouse(0, 0, wheel);
}

bool ble_click_mouse(uint8_t button, uint8_t click_count) {
  if (!inputMouse || !isIphoneConnected() || click_count == 0) return false;
  uint8_t pressed = button & (MOUSE_BUTTON_LEFT | MOUSE_BUTTON_RIGHT | MOUSE_BUTTON_MIDDLE);
  if (pressed == 0) pressed = MOUSE_BUTTON_LEFT;
  if (bleReportMutex && xSemaphoreTake(bleReportMutex, pdMS_TO_TICKS(1000)) != pdTRUE) return false;

  for (uint8_t i = 0; i < click_count; i++) {
    sendMouseReportLocked(pressed, 0, 0, 0);
    vTaskDelay(pdMS_TO_TICKS(55));
    sendMouseReportLocked(0, 0, 0, 0);
    vTaskDelay(pdMS_TO_TICKS(90));
  }
  if (bleReportMutex) xSemaphoreGive(bleReportMutex);
  return true;
}

bool ble_drag_mouse(int dx, int dy, uint32_t duration_ms, uint8_t button) {
  if (!inputMouse || !isIphoneConnected()) return false;
  uint8_t pressed = button & (MOUSE_BUTTON_LEFT | MOUSE_BUTTON_RIGHT | MOUSE_BUTTON_MIDDLE);
  if (pressed == 0) pressed = MOUSE_BUTTON_LEFT;
  if (bleReportMutex && xSemaphoreTake(bleReportMutex, pdMS_TO_TICKS(1000)) != pdTRUE) return false;

  sendMouseReportLocked(pressed, 0, 0, 0);
  vTaskDelay(pdMS_TO_TICKS(80));

  const int maxDragStep = 24;
  int totalSteps = max(abs(dx), abs(dy));
  totalSteps = (totalSteps + maxDragStep - 1) / maxDragStep;
  if (totalSteps < 1) totalSteps = 1;
  uint32_t delayMs = max<uint32_t>(12, duration_ms / (uint32_t)totalSteps);
  while (dx != 0 || dy != 0) {
    int stepX = dx > 0 ? min(dx, maxDragStep) : max(dx, -maxDragStep);
    int stepY = dy > 0 ? min(dy, maxDragStep) : max(dy, -maxDragStep);
    sendMouseReportLocked(pressed, stepX, stepY, 0);
    dx -= stepX;
    dy -= stepY;
    vTaskDelay(pdMS_TO_TICKS(delayMs));
  }
  sendMouseReportLocked(pressed, 0, 0, 0);
  vTaskDelay(pdMS_TO_TICKS(45));
  sendMouseReportLocked(0, 0, 0, 0);
  vTaskDelay(pdMS_TO_TICKS(45));
  if (bleReportMutex) xSemaphoreGive(bleReportMutex);
  return true;
}

void initBleKeyboard() {
  if (!bleReportMutex) {
    bleReportMutex = xSemaphoreCreateMutex();
  }
  Serial.println("[BLE HID] 正在初始化原生 BLE HID 键盘...");
  BLEDevice::init("SmartDesk AI");

  BLESecurity *pSecurity = new BLESecurity();
  pSecurity->setCapability(ESP_IO_CAP_NONE);
  pSecurity->setAuthenticationMode(ESP_LE_AUTH_REQ_SC_MITM_BOND);
  pSecurity->setInitEncryptionKey(ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK);
  pSecurity->setRespEncryptionKey(ESP_BLE_ENC_KEY_MASK | ESP_BLE_ID_KEY_MASK);
  pSecurity->setForceAuthentication(true);
  BLEDevice::setSecurityCallbacks(new BleSecurityCallbacks());

  BLEServer *pServer = BLEDevice::createServer();
  pServer->setCallbacks(new BleServerCallbacks());

  hidDevice = new BLEHIDDevice(pServer);
  hidDevice->manufacturer()->setValue("Espressif");
  hidDevice->pnp(0x02, 0x05ac, 0x820a, 0x0110);
  hidDevice->hidInfo(0x00, 0x01);
  hidDevice->reportMap((uint8_t *)hidReportDescriptor, sizeof(hidReportDescriptor));

  inputKeyboard = hidDevice->inputReport(REPORT_ID_KEYBOARD);
  outputKeyboard = hidDevice->outputReport(REPORT_ID_KEYBOARD);
  inputConsumer = hidDevice->inputReport(REPORT_ID_CONSUMER);
  inputMouse = hidDevice->inputReport(REPORT_ID_MOUSE);
  inputKeyboard->setCallbacks(new KeyboardReportCallbacks());
  inputConsumer->setCallbacks(new ConsumerReportCallbacks());
  inputMouse->setCallbacks(new MouseReportCallbacks());

  hidDevice->setBatteryLevel(100);
  hidDevice->startServices();

  BLEAdvertising *pAdvertising = BLEDevice::getAdvertising();
  pAdvertising->setAppearance(0x03C0); // Generic HID: keyboard + mouse composite
  pAdvertising->addServiceUUID(hidDevice->hidService()->getUUID());
  pAdvertising->setScanResponse(true);
  pAdvertising->setMinPreferred(0x06);
  pAdvertising->setMaxPreferred(0x12);

  BLEDevice::startAdvertising();
  Serial.println("[BLE HID] ✅ 蓝牙键盘 + 鼠标广播就绪: SmartDesk AI (请在 iPhone 蓝牙中配对「SmartDesk AI」)");
}

struct IphoneTaskParam {
  String action;
  String target;
};

// Used synchronously by the queue worker so its ACK follows the complete HID
// sequence. Legacy UI callers can still opt into a background launch task.
static bool runIphoneLaunch(const String& action, const String& target) {
  if (!isIphoneConnected() || target.length() == 0 || target.length() > 64) return false;
  for (size_t i = 0; i < target.length(); ++i) {
    if ((uint8_t)target[i] < 32 || (uint8_t)target[i] > 126) return false;
  }
  if (action == "open_app") {
    Serial.printf("[BLE HID] 🚀 正在通过 iOS Spotlight 极速拉起 App: %s\n", target.c_str());

    // 0. 唤醒屏幕并回到主屏幕
    ble_send_key(0x0B, 0x08, 80); // Cmd + H: 唤醒屏幕并返回主屏幕
    vTaskDelay(pdMS_TO_TICKS(150));
    ble_send_key(0x0B, 0x08, 80); // 再次发送 Cmd + H 确保处于主屏幕
    if (consumerSubscribed) {
      ble_send_consumer(CONSUMER_HOME, 50);
    }
    vTaskDelay(pdMS_TO_TICKS(400));

    // 1. 唤醒并弹起 Spotlight 聚焦搜索 (Cmd + Space)
    ble_send_key(0x2C, 0x08, 70); // 0x2C = Space, 0x08 = Left Cmd
    vTaskDelay(pdMS_TO_TICKS(500)); // 等待 iOS 聚焦搜索动画展开并聚焦输入框

    // 2. 模拟打字输入 App 拼音标识 (如 douyin, gaode)
    ble_type_string(target.c_str());
    vTaskDelay(pdMS_TO_TICKS(500)); // 等待 iOS 索引并高亮最佳候选

    // 3. 发送回车启动 App (连发两次回车：首发确认输入法拼音，次发确认启动 App)
    ble_send_key(0x28, 0, 70); // 0x28 = Return
    vTaskDelay(pdMS_TO_TICKS(350));
    ble_send_key(0x28, 0, 70); // 再次发送 Return
    Serial.println("[BLE HID] ✅ 回车已触发，App 已自动打开！");
  } else if (action == "search_content") {
    Serial.printf("[BLE HID] 🔍 正在通过 iOS Spotlight 全局搜索内容: %s\n", target.c_str());
    ble_send_key(0x0B, 0x08, 80); // Cmd + H: 唤醒屏幕并返回主屏幕
    vTaskDelay(pdMS_TO_TICKS(150));
    ble_send_key(0x0B, 0x08, 80);
    if (consumerSubscribed) {
      ble_send_consumer(CONSUMER_HOME, 50);
    }
    vTaskDelay(pdMS_TO_TICKS(400));
    ble_send_key(0x2C, 0x08, 70); // Cmd + Space 呼出聚焦
    vTaskDelay(pdMS_TO_TICKS(500));
    ble_type_string(target.c_str());
    vTaskDelay(pdMS_TO_TICKS(600));
    ble_send_key(0x28, 0, 70); // Return 进入搜索
    Serial.println("[BLE HID] ✅ 搜索指令已触发！");
  }

  return isIphoneConnected();
}

static void launchIphoneTask(void* param) {
  IphoneTaskParam* command = static_cast<IphoneTaskParam*>(param);
  runIphoneLaunch(command->action, command->target);
  delete command;
  vTaskDelete(NULL);
}

bool iphoneControl(const String& action, const String& target, bool waitUntilDone) {
  if (!isIphoneConnected()) {
    Serial.println("[BLE HID] ⚠️ iPhone 未连接蓝牙键盘，请在手机「设置 -> 蓝牙」列表中点击「SmartDesk AI」进行配对");
    return false;
  }
  if (action == "open_app" || action == "search_content") {
    if (target.length() == 0 || target.length() > 64) return false;
    if (waitUntilDone) return runIphoneLaunch(action, target);
    IphoneTaskParam* pCmd = new IphoneTaskParam{action, target};
    if (xTaskCreate(launchIphoneTask, "ble_launch", 4096, (void*)pCmd, 1, NULL) != pdPASS) {
      delete pCmd;
      return false;
    }
    return true;
  } else if (action == "next_video" || action == "scroll_down") {
    if (mouseSubscribed) {
      Serial.println("[BLE HID] ⬇️ 刷下一个短视频 (原生鼠标拖拽)");
      ble_move_mouse(-2400, -2400);
      ble_move_mouse(196, 520);
      ble_drag_mouse(0, -360, 420);
    } else {
      Serial.println("[BLE HID] ⬇️ 刷下一个短视频/下滑 (KEY_DOWN)");
      ble_send_key(0x51); // 0x51 = Down Arrow
    }
    return true;
  } else if (action == "prev_video" || action == "scroll_up") {
    if (mouseSubscribed) {
      Serial.println("[BLE HID] ⬆️ 刷上一个短视频 (原生鼠标拖拽)");
      ble_move_mouse(-2400, -2400);
      ble_move_mouse(196, 520);
      ble_drag_mouse(0, 360, 420);
    } else {
      Serial.println("[BLE HID] ⬆️ 刷上一个短视频/上滑 (KEY_UP)");
      ble_send_key(0x52); // 0x52 = Up Arrow
    }
    return true;
  } else if (action == "page_down") {
    Serial.println("[BLE HID] 📄 下翻一页 (Space)");
    ble_send_key(0x2C);
    return true;
  } else if (action == "page_up") {
    Serial.println("[BLE HID] 📄 上翻一页 (Shift + Space)");
    ble_send_key(0x2C, 0x02);
    return true;
  } else if (action == "scroll_top") {
    Serial.println("[BLE HID] 🔝 回到顶部 (Cmd + Up Arrow)");
    ble_send_key(0x52, 0x08);
    return true;
  } else if (action == "scroll_bottom") {
    Serial.println("[BLE HID] 🔚 滑到底部 (Cmd + Down Arrow)");
    ble_send_key(0x51, 0x08);
    return true;
  } else if (action == "pause") {
    Serial.println("[BLE HID] ⏯️ 暂停/继续播放 (MEDIA_PLAY_PAUSE)");
    ble_send_consumer(CONSUMER_PLAY_PAUSE);
    return true;
  } else if (action == "next_track") {
    Serial.println("[BLE HID] ⏭️ 下一首/切歌 (MEDIA_NEXT_TRACK)");
    ble_send_consumer(CONSUMER_NEXT_TRACK);
    return true;
  } else if (action == "prev_track") {
    Serial.println("[BLE HID] ⏮️ 上一首 (MEDIA_PREV_TRACK)");
    ble_send_consumer(CONSUMER_PREV_TRACK);
    return true;
  } else if (action == "vol_up") {
    Serial.println("[BLE HID] 🔊 调大音量 (MEDIA_VOLUME_UP)");
    ble_send_consumer(CONSUMER_VOLUME_UP);
    return true;
  } else if (action == "vol_down") {
    Serial.println("[BLE HID] 🔉 调小音量 (MEDIA_VOLUME_DOWN)");
    ble_send_consumer(CONSUMER_VOLUME_DN);
    return true;
  } else if (action == "mute") {
    Serial.println("[BLE HID] 🔇 静音 (MEDIA_MUTE)");
    ble_send_consumer(CONSUMER_MUTE);
    return true;
  } else if (action == "screenshot") {
    Serial.println("[BLE HID] 📸 手机截屏 (Cmd + Shift + 3)");
    ble_send_key(0x20, 0x0A, 80); // 0x20 = '3', 0x0A = Cmd + Shift
    return true;
  } else if (action == "lock_screen") {
    Serial.println("[BLE HID] 🔒 手机锁屏/熄屏 (Cmd + Ctrl + Q)");
    ble_send_key(0x14, 0x09, 80); // 0x14 = 'q', 0x09 = Cmd(0x08) + Ctrl(0x01)
    return true;
  } else if (action == "siri") {
    Serial.println("[BLE HID] 🎙️ 呼出 Siri 语音助手 (长按 Cmd + Space)");
    ble_send_key(0x2C, 0x08, 1200); // 0x2C = Space, 0x08 = Left Cmd, 1200ms
    return true;
  } else if (action == "home") {
    Serial.println("[BLE HID] 🏠 返回主屏幕 (Cmd + H)");
    ble_send_key(0x0B, 0x08, 80); // Cmd + H (官方 iOS 主屏幕快捷键)
    vTaskDelay(pdMS_TO_TICKS(150));
    ble_send_key(0x0B, 0x08, 80);
    if (consumerSubscribed) {
      ble_send_consumer(CONSUMER_HOME);
    }
    return true;
  } else if (action == "spotlight") {
    Serial.println("[BLE HID] 🔍 呼出 Spotlight 聚焦搜索 (Cmd + Space)");
    ble_send_key(0x2C, 0x08, 70);
    return true;
  } else if (action == "app_switcher") {
    Serial.println("[BLE HID] 🔄 后台多任务切换 (Cmd + Tab)");
    ble_send_key(0x2B, 0x08, 80); // Cmd + Tab
    return true;
  } else if (action == "bridge_trigger") {
    Serial.println("[BLE HID] 📸 静默触发 iPhone 快捷指令桥接 (Ctrl + Option + Cmd + S)");
    ble_send_key(0x16, 0x0D, 80); // 0x16 = 's', 0x0D = LeftCtrl(0x01) | LeftAlt(0x04) | LeftCmd(0x08)
    return true;
  } else {
    Serial.printf("[BLE HID] ⚠️ 未知动作: %s\n", action.c_str());
    return false;
  }
}

void iphoneControlMouse(const String& action, int dx, int dy, int wheel,
                        uint8_t button, uint32_t duration_ms) {
  if (!isIphoneConnected()) {
    Serial.println("[BLE HID] ⚠️ iPhone 未连接，忽略鼠标操作");
    return;
  }

  if (action == "mouse_move") {
    Serial.printf("[BLE HID] 🖱️ 相对移动 dx=%d dy=%d wheel=%d\n", dx, dy, wheel);
    ble_move_mouse(dx, dy, wheel);
  } else if (action == "mouse_click") {
    Serial.printf("[BLE HID] 🖱️ 点击 button=%u\n", button);
    ble_click_mouse(button, 1);
  } else if (action == "mouse_double_click") {
    Serial.printf("[BLE HID] 🖱️ 双击 button=%u\n", button);
    ble_click_mouse(button, 2);
  } else if (action == "mouse_drag") {
    Serial.printf("[BLE HID] 🖱️ 拖拽 dx=%d dy=%d duration=%lums\n", dx, dy, (unsigned long)duration_ms);
    ble_drag_mouse(dx, dy, duration_ms, button);
  } else if (action == "mouse_scroll") {
    Serial.printf("[BLE HID] 🖱️ 滚轮 delta=%d\n", wheel != 0 ? wheel : dy);
    ble_scroll_mouse(wheel != 0 ? wheel : dy);
  }
}

BleStatus getBleStatus() {
  BleStatus s;
  s.connected = isIphoneConnected();
  s.connectedCount = (hidDevice && hidDevice->hidService() && hidDevice->hidService()->getServer()) ? 
                     hidDevice->hidService()->getServer()->getConnectedCount() : 0;
  s.encrypted = bleEncrypted;
  s.bonded = bleBonded;
#if defined(CONFIG_NIMBLE_ENABLED)
  if (s.connectedCount > 0 && currentBleConnHandle != 0) {
    struct ble_gap_conn_desc desc;
    if (ble_gap_conn_find(currentBleConnHandle, &desc) == 0) {
      s.encrypted = desc.sec_state.encrypted;
      s.bonded = desc.sec_state.bonded;
    }
  }
#endif
  s.kbSubscribed = kbSubscribed;
  s.consumerSubscribed = consumerSubscribed;
  s.mouseSubscribed = mouseSubscribed;
  return s;
}

// 阻止 Arduino 3.x 启动时自动释放 BLE 内存
extern "C" bool bleInUse(void) { return true; }
extern "C" bool btInUse(void) { return true; }
