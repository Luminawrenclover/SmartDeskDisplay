#pragma once
#include <Arduino.h>
#include <ArduinoWebsockets.h>

void initWebSocketClient();
void checkWebSocketReconnect();
void pollWebSocket();

bool isWsConnected();
String getWsSessionId();
String getWsGatewayUrl();
void setWsGatewayUrl(const String& url);
uint32_t getWsConnectionCount();
unsigned long getLastWsActivityMs();

bool isTtsNetworkFinished();
void setTtsNetworkFinished(bool finished);

// 发送 WebSocket 协议帧
void wsSendHello();
bool wsSendWakeCheck(const int16_t* pcm_data, int sample_count);
void wsSendListenStart();
void wsSendListenStop();
void wsSendAudioChunk(const int16_t* chunk, size_t sampleCount);
void wsSendAudioBytes(const char* data, size_t len);
void wsSendQuery(const String& text);
void wsSendAbort();
