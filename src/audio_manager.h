#pragma once
#include <Arduino.h>
#include <driver/i2s_std.h>
#include <functional>
#include "config.h"

uint32_t getStreamPlayedBytes();

// 音频播放进度与声浪振幅回调 (解耦 UI 渲染)
typedef std::function<void(float voiceRms, float progressRatio)> AudioProgressCb;

void initAudioHardware();
void initAudioBuffers();

void setAudioProgressCallback(AudioProgressCb cb);

// 功放与硬件控制
void amp_unmute();
void amp_mute();
void setSpeakerSampleRate(uint32_t sampleRate);
void setSpeakerPins(int bclk, int lrc, int din);

int getSpeakerVolume();
void setSpeakerVolume(int vol);
int getSpkBclkPin();
int getSpkLrcPin();
int getSpkDinPin();

bool isMicReady();
bool isAmpReady();
bool isSpeakerActive();
unsigned long getLastSpeakerActiveMs();
void setAudioAborted(bool aborted);
bool getAudioAborted();

// 录音与预录环形缓冲操作
void pushPreroll(int16_t s);
void pushPrerollBatch(const int16_t* samples, size_t count);
int copyPrerollToRecord(int16_t* dst);
void resetPreroll();

int16_t* getRecordBuffer();
int getRecordedSamples();
void setRecordedSamples(int count);
void appendRecordedSample(int16_t s);

bool readMicRaw(int32_t* buffer, size_t bufBytes, size_t* bytesRead, TickType_t waitTicks = 20);

// 提示音与声调
void playTone(float freq, int duration_ms, float volume = 0.5f);
void playWakeChime();
void playBootChime();
void playConfirmChime();

// 完整 WAV 内存播放
void playWavBuffer(const uint8_t* wavData, size_t totalBytes);

// 实时流式 PCM 播放 (XiaoZhi 极速网关下发 16kHz 16-bit mono，RingBuffer 异步解耦)
void startStreamingAudio(uint32_t sampleRate = 16000);
void playStreamingPcmChunk(const uint8_t* pcm_mono, size_t len);
void stopStreamingAudio();
bool pushAudioStreamData(const uint8_t* pcm_mono, size_t len);
void flushAudioStream();
size_t getAudioStreamAvailable();
bool isAudioStreamDrained();
void abortAudioPlayback();
uint32_t getAudioDropCount();

// WAV 头部辅助工具
void make_wav_header(uint8_t* header, int pcmDataLen, int sampleRate);
