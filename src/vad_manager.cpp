#include "vad_manager.h"
#include <cmath>
#include "audio_manager.h"

// 内部算法状态
static float noiseFloor = 35.0f;           // 当前自适应估算的背景环境底噪 RMS
static float smoothedRms = 35.0f;          // 平滑瞬时 RMS
static volatile unsigned long guardUntilMs = 0; // 消隐保护期截止时间 (毫秒)
static volatile bool guardActive = false;  // 是否启用消隐保护期
static unsigned long silenceStartMs = 0;   // 静音起始时间 (毫秒)
static int speechTriggerFrames = 0;        // 连续高于说话门限的帧数
static size_t standbyVoicedSamples = 0;
static int bargeInFrames = 0;              // 连续高于打断门限的帧数
static float dcPrevX = 0.0f;               // INMP441 一阶高通去直流滤波器状态 x[n-1]
static float dcPrevY = 0.0f;               // INMP441 一阶高通去直流滤波器状态 y[n-1]
static bool dcInitialized = false;
static portMUX_TYPE vadSpinlock = portMUX_INITIALIZER_UNLOCKED;

void initVad() {
  portENTER_CRITICAL(&vadSpinlock);
  noiseFloor = 35.0f;
  smoothedRms = 35.0f;
  guardUntilMs = 0;
  guardActive = false;
  silenceStartMs = 0;
  speechTriggerFrames = 0;
  standbyVoicedSamples = 0;
  bargeInFrames = 0;
  dcPrevX = 0.0f;
  dcPrevY = 0.0f;
  dcInitialized = false;
  portEXIT_CRITICAL(&vadSpinlock);
}

float filterMicRawToPcm16(const int32_t* raw_samples, int16_t* out_pcm, size_t sample_count) {
  if (!raw_samples || sample_count == 0) return 0.0f;
  // INMP441 MEMS 麦克风自带数百至上千 LSB 硬件直流偏置；
  // 一阶高通滤波器 y[n] = x[n] - x[n-1] + 0.995 * y[n-1] (fc ≈ 12.7Hz @ 16kHz)
  // 完整保留人声频段 (85Hz~8kHz)，彻底消除直流偏置与桌面低频闷振！
  if (!dcInitialized) {
    dcPrevX = (float)(raw_samples[0] >> 14);
    dcPrevY = 0.0f;
    dcInitialized = true;
  }
  float prevX = dcPrevX;
  float prevY = dcPrevY;
  int64_t sq_sum = 0;
  for (size_t i = 0; i < sample_count; i++) {
    float x = (float)(raw_samples[i] >> 14);
    float y = x - prevX + 0.995f * prevY;
    prevX = x;
    prevY = y;
    int32_t clamped = constrain((int32_t)lroundf(y), -32768, 32767);
    int16_t s16 = (int16_t)clamped;
    if (out_pcm) out_pcm[i] = s16;
    sq_sum += (int64_t)s16 * s16;
  }
  dcPrevX = prevX;
  dcPrevY = prevY;
  return sqrtf((float)sq_sum / (float)sample_count);
}

float getVadNoiseFloor() { return noiseFloor; }
float getVadSmoothedRms() { return smoothedRms; }

float getVadSpeechStartThreshold() {
  // 说话起始门限：底噪的 2.20 倍 或 底噪 + 65.0 (取大者，强力过滤轻微键盘打字、桌椅摩擦与呼吸杂音)
  return max(noiseFloor * 2.20f, noiseFloor + 65.0f);
}

float getVadSilenceThreshold() {
  // 静音闭合门限：底噪的 1.40 倍 或 底噪 + 35.0 (取大者，说话停顿时能快速准确闭合，防止录制大量空白尾音)
  return max(noiseFloor * 1.40f, noiseFloor + 35.0f);
}

float getVadWakeThreshold() {
  // 待机唤醒起始门限：底噪的 3.5 倍 或 底噪 + 180.0 (取大者，兼顾唤醒灵敏度与抗噪)
  return max(noiseFloor * 3.50f, noiseFloor + 180.0f);
}

void triggerVadGuardWindow(uint32_t duration_ms) {
  portENTER_CRITICAL(&vadSpinlock);
  guardUntilMs = millis() + duration_ms;
  guardActive = true;
  speechTriggerFrames = 0;
  standbyVoicedSamples = 0;
  bargeInFrames = 0;
  silenceStartMs = 0;
  smoothedRms = noiseFloor;
  portEXIT_CRITICAL(&vadSpinlock);
}

bool isVadInGuardWindow() {
  bool active;
  unsigned long until;
  portENTER_CRITICAL(&vadSpinlock);
  active = guardActive;
  until = guardUntilMs;
  if (active && (long)(millis() - until) >= 0) {
    guardActive = false;
    active = false;
  }
  portEXIT_CRITICAL(&vadSpinlock);
  return active;
}

void resetVadSpeechState() {
  portENTER_CRITICAL(&vadSpinlock);
  speechTriggerFrames = 0;
  standbyVoicedSamples = 0;
  bargeInFrames = 0;
  silenceStartMs = 0;
  smoothedRms = noiseFloor;
  portEXIT_CRITICAL(&vadSpinlock);
}

VadEvent processVadFrame(const int32_t* raw_samples, size_t sample_count,
                         bool isListening, bool isRecording, bool isStandby, bool isPlaying,
                         float& out_rms, int16_t* out_pcm) {
  if (!raw_samples || sample_count == 0) {
    out_rms = 0.0f;
    return VAD_EVT_NONE;
  }

  unsigned long now = millis();

  // 1. 统一去直流高通滤波 + 16-bit 量化，单次加锁批量写入预录环形缓冲
  static int16_t local_pcm[256];
  int16_t* pcm_dst = out_pcm ? out_pcm : local_pcm;
  size_t safe_count = out_pcm ? sample_count : min(sample_count, (size_t)256);
  bool inGuard = isVadInGuardWindow();
  float instant_rms = filterMicRawToPcm16(raw_samples, pcm_dst, safe_count);
  if (!inGuard) {
    pushPrerollBatch(pcm_dst, safe_count);
  }
  out_rms = instant_rms;

  // 2. 消隐保护期判断 (Guard Window): 扬声器刚停播的数百毫秒内直接忽略所有麦克风触发
  if (inGuard) {
    return VAD_EVT_NONE;
  }

  // 3. 自适应底噪估算更新 (Asymmetric Leaky Integrator)
  // 严格限制更新条件：仅在既没有放音、也没有录音、也没有扬声器硬件启用的纯静音空档期更新
  bool canUpdateNoise = (!isPlaying && !isRecording && !isSpeakerActive());
  if (canUpdateNoise) {
    float upperSpeechLimit = getVadSpeechStartThreshold();
    if (instant_rms < upperSpeechLimit) {
      if (instant_rms < noiseFloor) {
        // 下降追踪较快 (适应环境从噪到静，如空调停转)
        noiseFloor = noiseFloor * 0.90f + instant_rms * 0.10f;
      } else {
        // 上升追踪极其缓慢 (防止间歇性人声、说话起音或偶发打字杂音将底噪快速拉高)
        noiseFloor = noiseFloor * 0.997f + instant_rms * 0.003f;
      }
      noiseFloor = constrain(noiseFloor, 12.0f, 600.0f);
    }
  }

  // 4. 计算当前动态门限
  float t_start = getVadSpeechStartThreshold();
  float t_silence = getVadSilenceThreshold();
  float t_wake = getVadWakeThreshold();

  // 4.1 扬声器发声中的声学消隐与自激保护
  // 在单麦克风且无硬件回声参考通道 (AEC) 的硬件环境下，扬声器声音 (数千 RMS) 会直接被麦克风拾取
  // 此处彻底阻断声学自激，杜绝扬声器声音被误判为插话或用户新起声，保障播报 100% 完整说完全句；插话打断请用实体 BOOT 键
  if (isPlaying || isSpeakerActive()) {
    bargeInFrames = 0;
    return VAD_EVT_NONE;
  }

  // 4.2 待机看板或全月日历大屏下的语音唤醒检测
  if (isStandby) {
    if (instant_rms > t_wake && instant_rms < 8500.0f) {
      standbyVoicedSamples += safe_count;
      smoothedRms = smoothedRms * 0.65f + instant_rms * 0.35f;
    } else {
      standbyVoicedSamples -= min(standbyVoicedSamples, safe_count);
      smoothedRms = smoothedRms * 0.90f + noiseFloor * 0.10f;
    }

    if (standbyVoicedSamples >= MIC_SAMPLE_RATE * 48 / 1000 && smoothedRms > (t_wake * 0.88f)) {
      standbyVoicedSamples = 0;
      return VAD_EVT_WAKE_DETECTED;
    }
    return VAD_EVT_NONE;
  }

  // 4.3 小智连续对话倾听阶段 (STATE_XIAOZHI_LISTENING)
  if (isListening) {
    if (!isRecording) {
      // 尚未开始说话：检测用户开始说话
      if (instant_rms > t_start && instant_rms < 8500.0f) {
        speechTriggerFrames++;
        smoothedRms = smoothedRms * 0.65f + instant_rms * 0.35f;
      } else {
        speechTriggerFrames = 0;
        smoothedRms = smoothedRms * 0.85f + noiseFloor * 0.15f;
      }

      if (speechTriggerFrames >= 4 && smoothedRms > t_start) {
        speechTriggerFrames = 0;
        silenceStartMs = 0;
        return VAD_EVT_SPEECH_START;
      }
    } else {
      // 正在录音推流中：检测说话停顿与静音
      if (instant_rms < t_silence) {
        if (silenceStartMs == 0) {
          silenceStartMs = now;
        } else if (now - silenceStartMs > 380) {
          // 静音超过 380ms 且处于推流中
          silenceStartMs = 0;
          return VAD_EVT_SPEECH_END;
        }
      } else {
        silenceStartMs = 0;
      }
    }
  }

  return VAD_EVT_NONE;
}
