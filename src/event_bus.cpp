#include "event_bus.h"
#include <cstring>

static QueueHandle_t g_eventQueue = NULL;
static const size_t EVENT_QUEUE_SIZE = 32;

void initEventBus() {
  if (!g_eventQueue) {
    g_eventQueue = xQueueCreate(EVENT_QUEUE_SIZE, sizeof(SystemEvent));
    if (g_eventQueue) {
      Serial.println("[EVENT BUS] 全局系统事件队列初始化成功 (容量 32)!");
    } else {
      Serial.println("[EVENT BUS] ERROR: 事件队列创建失败!");
    }
  }
}

bool postSystemEvent(SystemEventType type, int32_t val, const char* str) {
  if (!g_eventQueue) return false;
  SystemEvent evt;
  evt.type = type;
  evt.val = val;
  if (str) {
    strncpy(evt.text, str, sizeof(evt.text) - 1);
    evt.text[sizeof(evt.text) - 1] = '\0';
  } else {
    evt.text[0] = '\0';
  }
  return (xQueueSend(g_eventQueue, &evt, 0) == pdTRUE);
}

bool postSystemEventFromISR(SystemEventType type, int32_t val, const char* str) {
  if (!g_eventQueue) return false;
  SystemEvent evt;
  evt.type = type;
  evt.val = val;
  if (str) {
    strncpy(evt.text, str, sizeof(evt.text) - 1);
    evt.text[sizeof(evt.text) - 1] = '\0';
  } else {
    evt.text[0] = '\0';
  }
  BaseType_t xHigherPriorityTaskWoken = pdFALSE;
  BaseType_t res = xQueueSendFromISR(g_eventQueue, &evt, &xHigherPriorityTaskWoken);
  if (xHigherPriorityTaskWoken == pdTRUE) {
    portYIELD_FROM_ISR();
  }
  return (res == pdTRUE);
}

bool getSystemEvent(SystemEvent& evt, TickType_t waitTicks) {
  if (!g_eventQueue) return false;
  return (xQueueReceive(g_eventQueue, &evt, waitTicks) == pdTRUE);
}
