#pragma once
#include <Arduino.h>

// VAD 语音活动检测事件类型
enum VadEvent {
  VAD_EVT_NONE = 0,
  VAD_EVT_WAKE_DETECTED,  // 待机下检测到疑似唤醒语音 (信噪比高且能量持续)
  VAD_EVT_SPEECH_START,   // 对话倾听下检测到用户开始说话
  VAD_EVT_SPEECH_END,     // 对话倾听下检测到用户停顿静音
  VAD_EVT_BARGE_IN        // 播报中检测到用户插话打断
};

// 初始化自适应动态底噪 VAD 引擎
void initVad();

// 统一 INMP441 去直流高通滤波 + 32->16bit 量化（消除硬件直流偏置，防止误唤醒与 ASR 失真）
float filterMicRawToPcm16(const int32_t* raw_samples, int16_t* out_pcm, size_t sample_count);

// 核心处理函数：处理麦克风原始采样帧
// 自动去直流滤波量化、推入预录、自适应更新背景底噪、判定各状态转移；若传入 out_pcm 则同时输出洁净 16-bit PCM
VadEvent processVadFrame(const int32_t* raw_samples, size_t sample_count,
                         bool isListening, bool isRecording, bool isStandby, bool isPlaying,
                         float& out_rms, int16_t* out_pcm = nullptr);

// 获取当前自适应估算的背景底噪 RMS
float getVadNoiseFloor();

// 获取当前平滑后的 RMS
float getVadSmoothedRms();

// 获取各项动态门限阈值 (基于 SNR 信噪比自适应计算)
float getVadSpeechStartThreshold();
float getVadSilenceThreshold();
float getVadWakeThreshold();

// 重置对话状态 (重置连续帧计数、静音计时等)
void resetVadSpeechState();

// 触发消隐保护期 (Guard Window)：忽略指定毫秒内的麦克风触发，防扬声器余音反射自激
void triggerVadGuardWindow(uint32_t duration_ms = 350);

// 查询是否处于消隐保护期内
bool isVadInGuardWindow();
