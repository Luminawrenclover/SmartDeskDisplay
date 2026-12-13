#include "audio_manager.h"
#include "ws_gateway.h"
#include <Preferences.h>
#include <cmath>
#include <atomic>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <freertos/semphr.h>
#include <freertos/stream_buffer.h>

// 只累计送入 I2S 的单声道有效载荷，排除补零、提示音和网络预缓冲。
static std::atomic<uint32_t> streamPlayedBytes{0};
uint32_t getStreamPlayedBytes() { return streamPlayedBytes.load(std::memory_order_relaxed); }

static i2s_chan_handle_t rx_handle = NULL;
static i2s_chan_handle_t tx_handle = NULL;
static SemaphoreHandle_t i2sTxMutex = NULL;
static SemaphoreHandle_t prerollMutex = NULL;
static bool mic_ready = false;
static bool amp_ready = false;
static bool tx_channel_enabled = false;

static int spkBclkPin = DEFAULT_SPK_BCLK;
static int spkLrcPin  = DEFAULT_SPK_LRC;
static int spkDinPin  = DEFAULT_SPK_DIN;
static int speakerVolume = 45;
static uint32_t currentSpkSampleRate = SPK_SAMPLE_RATE;

static int16_t* record_buffer = NULL;
static int recorded_samples = 0;
static int16_t* preroll_buf = NULL;
static int preroll_idx = 0;
static bool preroll_full = false;

static StreamBufferHandle_t audioStreamBuffer = NULL;
static TaskHandle_t audioPlayTaskHandle = NULL;
static constexpr uint32_t STREAM_SAMPLE_RATE = 16000;
static constexpr size_t TX_DMA_FRAMES = 256;
static constexpr size_t TX_DMA_DESCRIPTORS = 4;
static constexpr size_t STREAM_PREFILL_BYTES = STREAM_SAMPLE_RATE * sizeof(int16_t) * 180 / 1000;
static constexpr unsigned long STREAM_DMA_MS = TX_DMA_FRAMES * TX_DMA_DESCRIPTORS * 1000 / STREAM_SAMPLE_RATE;
static volatile bool streamPlaybackActive = false;

static AudioProgressCb audioProgressCb = nullptr;
static volatile uint32_t audioDropCount = 0;

void setAudioProgressCallback(AudioProgressCb cb) {
  audioProgressCb = cb;
}

inline void amp_unmute() {
  pinMode(SPK_SD_PIN, OUTPUT);
  digitalWrite(SPK_SD_PIN, HIGH);
  delay(5);
}

inline void amp_mute() {
  pinMode(SPK_SD_PIN, OUTPUT);
  digitalWrite(SPK_SD_PIN, LOW);
}

int getSpeakerVolume() { return speakerVolume; }
int getSpkBclkPin() { return spkBclkPin; }
int getSpkLrcPin() { return spkLrcPin; }
int getSpkDinPin() { return spkDinPin; }
bool isMicReady() { return mic_ready; }
bool isAmpReady() { return amp_ready; }

static volatile unsigned long lastSpeakerActiveMs = 0;
static volatile bool isAudioAborted = false;

static inline unsigned long safeElapsedMs(unsigned long startMs) {
  long diff = (long)(millis() - startMs);
  return diff > 0 ? (unsigned long)diff : 0UL;
}

bool isSpeakerActive() {
  if (tx_channel_enabled) return true;
  if (audioStreamBuffer && xStreamBufferBytesAvailable(audioStreamBuffer) > 0) return true;
  if (lastSpeakerActiveMs > 0 && safeElapsedMs(lastSpeakerActiveMs) < 500) return true;
  return false;
}
unsigned long getLastSpeakerActiveMs() { return lastSpeakerActiveMs; }
void setAudioAborted(bool aborted) { isAudioAborted = aborted; }
bool getAudioAborted() { return isAudioAborted; }

int16_t* getRecordBuffer() { return record_buffer; }
int getRecordedSamples() { return recorded_samples; }
void setRecordedSamples(int count) { recorded_samples = count; }
void appendRecordedSample(int16_t s) {
  if (record_buffer && recorded_samples < MAX_RECORD_SAMPLES) {
    record_buffer[recorded_samples++] = s;
  }
}

void setSpeakerVolume(int vol) {
  int newVol = constrain(vol, 0, 100);
  if (newVol == speakerVolume) return;
  speakerVolume = newVol;
  Preferences prefs;
  prefs.begin("spk_cfg", false);
  prefs.putInt("vol", speakerVolume);
  prefs.end();
}

void pushPreroll(int16_t s) {
  if (!preroll_buf) return;
  if (prerollMutex && xSemaphoreTake(prerollMutex, pdMS_TO_TICKS(10)) != pdTRUE) return;
  preroll_buf[preroll_idx++] = s;
  if (preroll_idx >= PREROLL_SAMPLES) {
    preroll_idx = 0;
    preroll_full = true;
  }
  if (prerollMutex) xSemaphoreGive(prerollMutex);
}

void pushPrerollBatch(const int16_t* samples, size_t count) {
  if (!preroll_buf || !samples || count == 0) return;
  if (prerollMutex && xSemaphoreTake(prerollMutex, pdMS_TO_TICKS(15)) != pdTRUE) return;
  for (size_t i = 0; i < count; i++) {
    preroll_buf[preroll_idx++] = samples[i];
    if (preroll_idx >= PREROLL_SAMPLES) {
      preroll_idx = 0;
      preroll_full = true;
    }
  }
  if (prerollMutex) xSemaphoreGive(prerollMutex);
}

int copyPrerollToRecord(int16_t* dst) {
  if (!preroll_buf || !dst) return 0;
  if (prerollMutex && xSemaphoreTake(prerollMutex, pdMS_TO_TICKS(50)) != pdTRUE) return 0;
  int copied = 0;
  if (!preroll_full) {
    memcpy(dst, preroll_buf, preroll_idx * sizeof(int16_t));
    copied = preroll_idx;
  } else {
    int first_part = PREROLL_SAMPLES - preroll_idx;
    memcpy(dst, preroll_buf + preroll_idx, first_part * sizeof(int16_t));
    memcpy(dst + first_part, preroll_buf, preroll_idx * sizeof(int16_t));
    copied = PREROLL_SAMPLES;
  }
  if (prerollMutex) xSemaphoreGive(prerollMutex);
  return copied;
}

void resetPreroll() {
  if (prerollMutex && xSemaphoreTake(prerollMutex, pdMS_TO_TICKS(50)) != pdTRUE) return;
  preroll_idx = 0;
  preroll_full = false;
  if (preroll_buf) {
    memset(preroll_buf, 0, PREROLL_SAMPLES * sizeof(int16_t));
  }
  if (prerollMutex) xSemaphoreGive(prerollMutex);
}

void initAudioBuffers() {
  record_buffer = (int16_t*)ps_malloc(MAX_RECORD_SAMPLES * sizeof(int16_t));
  preroll_buf = (int16_t*)ps_malloc(PREROLL_SAMPLES * sizeof(int16_t));
  if (preroll_buf) {
    memset(preroll_buf, 0, PREROLL_SAMPLES * sizeof(int16_t));
  }
  preroll_idx = 0;
  preroll_full = false;

  // 在 PSRAM 中开辟 256KB 流式音频环形缓冲 (StreamBuffer)
  // 注意：FreeRTOS StaticStreamBuffer_t 必须在内部 DRAM，storage 在 PSRAM (需 +1 字节)
  const size_t STREAM_BUF_SIZE = 262144; // 256KB (约 8.2 秒 16kHz 16-bit 单声道音频)
  static StaticStreamBuffer_t stream_struct; // 静态分配在内部 BSS/DRAM，绝对安全
  uint8_t* stream_storage = (uint8_t*)ps_malloc(STREAM_BUF_SIZE + 1);
  if (stream_storage) {
    audioStreamBuffer = xStreamBufferCreateStatic(STREAM_BUF_SIZE, 512, stream_storage, &stream_struct);
    Serial.println("[PSRAM] Audio stream buffer (256KB) allocated in PSRAM successfully!");
  } else {
    audioStreamBuffer = xStreamBufferCreate(32768, 512);
  }

  if (record_buffer && preroll_buf) {
    Serial.println("[PSRAM] Audio record buffer & pre-roll ring buffer allocated successfully!");
  } else {
    Serial.println("[PSRAM] ERROR: Failed to allocate PSRAM audio buffers!");
  }
}

void setSpeakerSampleRate(uint32_t sampleRate) {
  if (!tx_handle || sampleRate == currentSpkSampleRate) return;
  if (tx_channel_enabled) {
    i2s_channel_disable(tx_handle);
    tx_channel_enabled = false;
  }
  i2s_std_clk_config_t clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(sampleRate);
  if (i2s_channel_reconfig_std_clock(tx_handle, &clk_cfg) == ESP_OK) {
    currentSpkSampleRate = sampleRate;
    Serial.printf("[I2S] 功放采样率切换为: %u Hz\n", (unsigned int)sampleRate);
  }
}

void setSpeakerPins(int bclk, int lrc, int din) {
  if (!i2sTxMutex) {
    i2sTxMutex = xSemaphoreCreateMutex();
  }
  if (i2sTxMutex && xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(500)) != pdTRUE) {
    Serial.println("[I2S] 获取功放互斥锁超时，取消切换引脚");
    return;
  }
  if (tx_handle) {
    if (tx_channel_enabled) {
      i2s_channel_disable(tx_handle);
      tx_channel_enabled = false;
    }
    i2s_del_channel(tx_handle);
    tx_handle = NULL;
    amp_ready = false;
  }
  spkBclkPin = bclk;
  spkLrcPin  = lrc;
  spkDinPin  = din;

  i2s_chan_config_t tx_chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_1, I2S_ROLE_MASTER);
  tx_chan_cfg.dma_desc_num = TX_DMA_DESCRIPTORS;
  tx_chan_cfg.dma_frame_num = TX_DMA_FRAMES;
  tx_chan_cfg.auto_clear = true;

  if (i2s_new_channel(&tx_chan_cfg, &tx_handle, NULL) == ESP_OK) {
    i2s_std_config_t tx_std_cfg = {
      .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(SPK_SAMPLE_RATE),
      .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_STEREO),
      .gpio_cfg = {
        .mclk = I2S_GPIO_UNUSED,
        .bclk = (gpio_num_t)spkBclkPin,
        .ws   = (gpio_num_t)spkLrcPin,
        .dout = (gpio_num_t)spkDinPin,
        .din  = I2S_GPIO_UNUSED,
        .invert_flags = {
          .mclk_inv = false,
          .bclk_inv = false,
          .ws_inv   = false,
        },
      },
    };
    tx_std_cfg.slot_cfg.slot_bit_width = I2S_SLOT_BIT_WIDTH_32BIT;
    tx_std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_BOTH;
    if (i2s_channel_init_std_mode(tx_handle, &tx_std_cfg) == ESP_OK) {
      currentSpkSampleRate = SPK_SAMPLE_RATE;
      amp_ready = true;
      tx_channel_enabled = false;
      Serial.printf("[I2S] MAX98357A 配置成功: BCLK=%d, LRC=%d, DIN=%d\n", spkBclkPin, spkLrcPin, spkDinPin);
    }
  }
  if (i2sTxMutex) xSemaphoreGive(i2sTxMutex);
}

static void initMicI2S() {
  if (rx_handle) {
    i2s_channel_disable(rx_handle);
    i2s_del_channel(rx_handle);
    rx_handle = NULL;
    mic_ready = false;
  }
  i2s_chan_config_t rx_chan_cfg = I2S_CHANNEL_DEFAULT_CONFIG(I2S_NUM_0, I2S_ROLE_MASTER);
  rx_chan_cfg.dma_desc_num = 8;
  rx_chan_cfg.dma_frame_num = 256;

  if (i2s_new_channel(&rx_chan_cfg, NULL, &rx_handle) == ESP_OK) {
    i2s_std_config_t rx_std_cfg = {
      .clk_cfg = I2S_STD_CLK_DEFAULT_CONFIG(MIC_SAMPLE_RATE),
      .slot_cfg = I2S_STD_PHILIPS_SLOT_DEFAULT_CONFIG(I2S_DATA_BIT_WIDTH_32BIT, I2S_SLOT_MODE_MONO),
      .gpio_cfg = {
        .mclk = I2S_GPIO_UNUSED,
        .bclk = (gpio_num_t)I2S_MIC_SCK,
        .ws   = (gpio_num_t)I2S_MIC_WS,
        .dout = I2S_GPIO_UNUSED,
        .din  = (gpio_num_t)I2S_MIC_SD,
        .invert_flags = {
          .mclk_inv = false,
          .bclk_inv = false,
          .ws_inv   = false,
        },
      },
    };
    rx_std_cfg.slot_cfg.slot_mask = I2S_STD_SLOT_LEFT;
    if (i2s_channel_init_std_mode(rx_handle, &rx_std_cfg) == ESP_OK &&
        i2s_channel_enable(rx_handle) == ESP_OK) {
      mic_ready = true;
      Serial.println("[I2S] INMP441 Microphone RX ready (Mono Left)!");
    }
  }
}

static void audioPlayTask(void* param) {
  static int16_t mono[TX_DMA_FRAMES];
  static int16_t stereo[TX_DMA_FRAMES * 2];
  unsigned long lastStreamUi = 0;
  unsigned long lastWriteMs = 0;

  while (true) {
    if (!audioStreamBuffer || isAudioAborted) {
      vTaskDelay(pdMS_TO_TICKS(4));
      continue;
    }

    bool finished = isTtsNetworkFinished();
    size_t queued = getAudioStreamAvailable();
    if (!streamPlaybackActive && queued > 0 && (queued >= STREAM_PREFILL_BYTES || finished)) {
      streamPlaybackActive = true;
      startStreamingAudio(STREAM_SAMPLE_RATE);
      lastWriteMs = millis();
    }

    // Do not consume a partial DMA block until the final PCM frame arrives.
    if (!streamPlaybackActive || (queued < sizeof(mono) && (!finished || queued == 0))) {
      // Once DMA drains, collect another prefill before resuming after a network stall.
      if (streamPlaybackActive && safeElapsedMs(lastWriteMs) >= STREAM_DMA_MS) {
        stopStreamingAudio();
      }
      vTaskDelay(pdMS_TO_TICKS(4));
      continue;
    }

    size_t bytesRead = xStreamBufferReceive(audioStreamBuffer, (uint8_t*)mono, sizeof(mono), 0);

    if (bytesRead > 0 && !isAudioAborted) {
      size_t numSamples = bytesRead / sizeof(int16_t);

      float volScale = (float)speakerVolume / 100.0f;
      int64_t chunkSq = 0;
      for (size_t k = 0; k < numSamples; k++) {
        int32_t s = (int32_t)(mono[k] * volScale);
        if (s > 24000) s = 24000 + (s - 24000) / 4;
        else if (s < -24000) s = -24000 + (s + 24000) / 4;
        if (s > 32767) s = 32767;
        if (s < -32768) s = -32768;

        stereo[k * 2]     = (int16_t)s;
        stereo[k * 2 + 1] = (int16_t)s;
        chunkSq += (int64_t)s * s;
      }

      if (i2sTxMutex && xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(100)) == pdTRUE) {
        if (tx_channel_enabled && tx_handle && !isAudioAborted) {
          // Pad the final samples so the unfilled part of the DMA block stays silent.
          memset(stereo + numSamples * 2, 0, (TX_DMA_FRAMES - numSamples) * 2 * sizeof(int16_t));
          size_t written = 0;
          esp_err_t result = i2s_channel_write(tx_handle, stereo, sizeof(stereo), &written, 100);
          lastWriteMs = millis();
          lastSpeakerActiveMs = lastWriteMs;
          if (result != ESP_OK || written != sizeof(stereo)) {
            Serial.printf("[I2S] 播放写入失败: %s (%u/%u 字节)\n", esp_err_to_name(result),
                          (unsigned int)written, (unsigned int)sizeof(stereo));
          } else {
            streamPlayedBytes.fetch_add(bytesRead, std::memory_order_relaxed);
          }
        }
        xSemaphoreGive(i2sTxMutex);
      }

      unsigned long nowMs = millis();
      if (nowMs - lastStreamUi >= 100 && numSamples > 0) {
        lastStreamUi = nowMs;
        float voiceRms = sqrtf((float)chunkSq / numSamples);
        if (audioProgressCb) {
          audioProgressCb(voiceRms * 0.15f, 0.0f);
        }
      }
    }
  }
}

void initAudioHardware() {
  if (!i2sTxMutex) {
    i2sTxMutex = xSemaphoreCreateMutex();
  }
  if (!prerollMutex) {
    prerollMutex = xSemaphoreCreateMutex();
  }
  pinMode(SPK_GAIN_PIN, OUTPUT);
  digitalWrite(SPK_GAIN_PIN, HIGH); // +6dB 黄金低失真
  amp_mute();

  pinMode(AUX_PWR_PIN, OUTPUT);
  digitalWrite(AUX_PWR_PIN, HIGH);

  initMicI2S();

  Preferences prefs;
  prefs.begin("spk_cfg", true);
  speakerVolume = constrain(prefs.getInt("vol", 45), 0, 100);
  prefs.end();

  // 功放 I2S 引脚统一由板型定义文件 boards/*.h 决定，避免 NVS 旧值覆盖自定义板型接线
  spkBclkPin = DEFAULT_SPK_BCLK;
  spkLrcPin  = DEFAULT_SPK_LRC;
  spkDinPin  = DEFAULT_SPK_DIN;

  setSpeakerPins(spkBclkPin, spkLrcPin, spkDinPin);
  initAudioBuffers();

  if (!audioPlayTaskHandle) {
    xTaskCreatePinnedToCore(audioPlayTask, "AudioPlayTask", 8192, NULL, 12, &audioPlayTaskHandle, 1);
    Serial.println("[FreeRTOS] Audio playback streaming task started on Core 1 (8KB Stack, Priority 12)!");
  }
}

bool readMicRaw(int32_t* buffer, size_t bufBytes, size_t* bytesRead, TickType_t waitTicks) {
  if (!mic_ready || !rx_handle) return false;
  esp_err_t result = i2s_channel_read(rx_handle, buffer, bufBytes, bytesRead, pdTICKS_TO_MS(waitTicks));
  return (result == ESP_OK || result == ESP_ERR_TIMEOUT) && *bytesRead >= sizeof(int32_t);
}

void playTone(float freq, int duration_ms, float volume) {
  if (!amp_ready || !tx_handle) return;
  if (i2sTxMutex && xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    amp_unmute();
    setSpeakerSampleRate(SPK_SAMPLE_RATE);
    if (!tx_channel_enabled) {
      i2s_channel_enable(tx_handle);
      tx_channel_enabled = true;
    }

    int16_t lead_zeros[32 * 2] = {0};
    size_t lead_w = 0;
    i2s_channel_write(tx_handle, lead_zeros, sizeof(lead_zeros), &lead_w, 50);

    const int sampleRate = SPK_SAMPLE_RATE;
    int totalSamples = (sampleRate * duration_ms) / 1000;
    const int CHUNK = 128;
    int16_t buffer[CHUNK * 2];

    float phase = 0.0f;
    float phaseInc = 2.0f * (float)M_PI * freq / (float)sampleRate;
    float actualVolume = volume * ((float)speakerVolume / 100.0f);
    float maxAmp = 32767.0f * actualVolume;

    int samplesGenerated = 0;
    while (samplesGenerated < totalSamples) {
      int toGen = min(CHUNK, totalSamples - samplesGenerated);
      for (int i = 0; i < toGen; i++) {
        float env = 1.0f;
        int cur = samplesGenerated + i;
        if (cur < 60) env = (float)cur / 60.0f;
        else if (cur > totalSamples - 120) env = (float)(totalSamples - cur) / 120.0f;

        int16_t s = (int16_t)(sinf(phase) * maxAmp * env);
        phase += phaseInc;
        if (phase >= 2.0f * (float)M_PI) phase -= 2.0f * (float)M_PI;

        buffer[i * 2] = s;
        buffer[i * 2 + 1] = s;
      }
      size_t written = 0;
      i2s_channel_write(tx_handle, buffer, toGen * 2 * sizeof(int16_t), &written, 100);
      samplesGenerated += toGen;
    }

    int16_t zeros[64 * 2] = {0};
    size_t written = 0;
    i2s_channel_write(tx_handle, zeros, sizeof(zeros), &written, 50);
    delay(duration_ms > 100 ? 100 : duration_ms);
    if (tx_channel_enabled) {
      i2s_channel_disable(tx_handle);
      tx_channel_enabled = false;
    }
    amp_mute();
    lastSpeakerActiveMs = millis();
    xSemaphoreGive(i2sTxMutex);
  }
}

void playWakeChime() {
  if (!amp_ready || !tx_handle) return;
  playTone(880.0f, 90, 0.45f);
  delay(15);
  playTone(1318.5f, 180, 0.55f);
}

void playBootChime() {
  if (!amp_ready || !tx_handle) return;
  playTone(523.25f, 70, 0.35f);
  playTone(659.25f, 70, 0.40f);
  playTone(783.99f, 70, 0.45f);
  playTone(1046.50f, 150, 0.50f);
}

void playConfirmChime() {
  if (!amp_ready || !tx_handle) return;
  playTone(784.0f, 60, 0.4f);
  playTone(1046.5f, 120, 0.45f);
}

void playWavBuffer(const uint8_t* wavData, size_t totalBytes) {
  if (!amp_ready || !tx_handle || totalBytes < 44) return;

  uint32_t sampleRate = 22050;
  const int16_t* rawSamples = nullptr;
  size_t totalSamples = 0;

  // 动态解析 RIFF 块结构
  if (totalBytes > 12 && memcmp(wavData, "RIFF", 4) == 0 && memcmp(wavData + 8, "WAVE", 4) == 0) {
    size_t off = 12;
    while (off + 8 <= totalBytes) {
      uint32_t cSize = *(const uint32_t*)(wavData + off + 4);
      if (memcmp(wavData + off, "fmt ", 4) == 0 && cSize >= 16) {
        sampleRate = *(const uint32_t*)(wavData + off + 8 + 4);
      } else if (memcmp(wavData + off, "data", 4) == 0) {
        if (off + 8 + cSize > totalBytes) cSize = totalBytes - (off + 8);
        rawSamples = (const int16_t*)(wavData + off + 8);
        totalSamples = cSize / sizeof(int16_t);
        break;
      }
      off += 8 + cSize;
      if (cSize % 2 != 0) off++;
    }
  }

  if (!rawSamples) {
    rawSamples = (const int16_t*)(wavData + 44);
    totalSamples = (totalBytes > 44) ? ((totalBytes - 44) / sizeof(int16_t)) : 0;
  }
  if (sampleRate < 8000 || sampleRate > 96000) sampleRate = 22050;
  if (totalSamples == 0 || !i2sTxMutex) return;

  if (xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(150)) != pdTRUE) return;

  amp_unmute();
  setSpeakerSampleRate(sampleRate);
  if (!tx_channel_enabled) {
    i2s_channel_enable(tx_handle);
    tx_channel_enabled = true;
  }

  static const int16_t lead_zeros[64 * 2] = {0};
  size_t lead_w = 0;
  i2s_channel_write(tx_handle, lead_zeros, sizeof(lead_zeros), &lead_w, 50);

  size_t startSample = 0;
  for (size_t s = 0; s < min(totalSamples, (size_t)(sampleRate * 0.4f)); s++) {
    if (abs(rawSamples[s]) > 250) {
      startSample = (s > 200) ? (s - 200) : 0;
      break;
    }
  }

  float volScale = (float)speakerVolume / 100.0f;
  const int BATCH_SAMPLES = 512;
  static int16_t stereoChunk[BATCH_SAMPLES * 2];
  unsigned long lastScreenUpdate = 0;

  for (size_t i = startSample; i < totalSamples; i += BATCH_SAMPLES) {
    if (digitalRead(BOOT_BTN_PIN) == LOW) {
      Serial.println("[BARGE-IN] 播报中按下 BOOT 键，打断播报！");
      break;
    }

    int curBatch = min((size_t)BATCH_SAMPLES, totalSamples - i);
    int64_t curBatchSq = 0;
    for (int k = 0; k < curBatch; k++) {
      int32_t s = (int32_t)(rawSamples[i + k] * volScale);
      if (s > 24000) s = 24000 + (s - 24000) / 4;
      else if (s < -24000) s = -24000 + (s + 24000) / 4;
      if (s > 32767) s = 32767;
      if (s < -32768) s = -32768;

      stereoChunk[k * 2]     = (int16_t)s;
      stereoChunk[k * 2 + 1] = (int16_t)s;
      curBatchSq += (int64_t)s * s;
    }
    size_t written = 0;
    i2s_channel_write(tx_handle, stereoChunk, curBatch * 2 * sizeof(int16_t), &written, portMAX_DELAY);

    unsigned long curMs = millis();
    if (curMs - lastScreenUpdate >= 110 && (totalSamples - startSample) > 0) {
      lastScreenUpdate = curMs;
      float progress = (float)(i - startSample) / (float)(totalSamples - startSample);
      float voiceRms = sqrtf((float)curBatchSq / curBatch);
      if (audioProgressCb) {
        audioProgressCb(voiceRms * 0.15f, progress);
      }
    }
  }

  static const int16_t zeros[64 * 2] = {0};
  size_t written = 0;
  i2s_channel_write(tx_handle, zeros, sizeof(zeros), &written, 50);
  delay(150);

  if (tx_channel_enabled) {
    i2s_channel_disable(tx_handle);
    tx_channel_enabled = false;
  }
  amp_mute();
  lastSpeakerActiveMs = millis();
  xSemaphoreGive(i2sTxMutex);

  if (audioProgressCb) {
    audioProgressCb(0.0f, 1.0f);
  }
}

void startStreamingAudio(uint32_t sampleRate) {
  if (!amp_ready || !tx_handle || !i2sTxMutex) return;
  if (xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    lastSpeakerActiveMs = millis();
    amp_unmute();
    setSpeakerSampleRate(sampleRate);
    if (!tx_channel_enabled) {
      if (i2s_channel_enable(tx_handle) == ESP_OK) {
        tx_channel_enabled = true;
      }
    }
    xSemaphoreGive(i2sTxMutex);
  }
}

bool pushAudioStreamData(const uint8_t* pcm_mono, size_t len) {
  if (!audioStreamBuffer || len == 0 || len % sizeof(int16_t) != 0 || isAudioAborted) return false;

  // WebSocket 回调运行在网络任务中，绝不能阻塞等待播放队列。
  // 若缓冲已满则丢弃整帧，并计数供设备诊断。
  if (xStreamBufferSpacesAvailable(audioStreamBuffer) < len) {
    audioDropCount = audioDropCount + 1;
    static unsigned long lastDropLog = 0;
    unsigned long now = millis();
    if (now - lastDropLog > 1000) {
      lastDropLog = now;
      Serial.printf("[AUDIO] 流缓冲已满，丢弃 %u 字节音频帧\n", (unsigned int)len);
    }
    return false;
  }
  size_t sent = xStreamBufferSend(audioStreamBuffer, pcm_mono, len, 0);
  return sent == len;
}

uint32_t getAudioDropCount() {
  return audioDropCount;
}

void flushAudioStream() {
  if (audioStreamBuffer) {
    xStreamBufferReset(audioStreamBuffer);
  }
}

size_t getAudioStreamAvailable() {
  if (!audioStreamBuffer) return 0;
  return xStreamBufferBytesAvailable(audioStreamBuffer);
}

bool isAudioStreamDrained() {
  return getAudioStreamAvailable() == 0 && !streamPlaybackActive;
}

void playStreamingPcmChunk(const uint8_t* pcm_mono, size_t len) {
  pushAudioStreamData(pcm_mono, len);
}

void stopStreamingAudio() {
  if (!tx_handle || !i2sTxMutex) return;
  if (xSemaphoreTake(i2sTxMutex, pdMS_TO_TICKS(150)) == pdTRUE) {
    if (tx_channel_enabled && tx_handle) {
      static const int16_t zeros[64 * 2] = {0};
      size_t written = 0;
      i2s_channel_write(tx_handle, zeros, sizeof(zeros), &written, 50);
      delay(20);
      i2s_channel_disable(tx_handle);
      tx_channel_enabled = false;
      amp_mute();
      lastSpeakerActiveMs = millis();
    }
    streamPlaybackActive = false;
    xSemaphoreGive(i2sTxMutex);
  }
}

void abortAudioPlayback() {
  isAudioAborted = true;
  flushAudioStream();
  stopStreamingAudio();
}

void make_wav_header(uint8_t* header, int pcmDataLen, int sampleRate) {
  int totalDataLen = pcmDataLen + 36;
  int byteRate = sampleRate * 1 * 2;
  header[0] = 'R'; header[1] = 'I'; header[2] = 'F'; header[3] = 'F';
  header[4] = (uint8_t)(totalDataLen & 0xff);
  header[5] = (uint8_t)((totalDataLen >> 8) & 0xff);
  header[6] = (uint8_t)((totalDataLen >> 16) & 0xff);
  header[7] = (uint8_t)((totalDataLen >> 24) & 0xff);
  header[8] = 'W'; header[9] = 'A'; header[10] = 'V'; header[11] = 'E';
  header[12] = 'f'; header[13] = 'm'; header[14] = 't'; header[15] = ' ';
  header[16] = 16; header[17] = 0; header[18] = 0; header[19] = 0;
  header[20] = 1; header[21] = 0;
  header[22] = 1; header[23] = 0;
  header[24] = (uint8_t)(sampleRate & 0xff);
  header[25] = (uint8_t)((sampleRate >> 8) & 0xff);
  header[26] = (uint8_t)((sampleRate >> 16) & 0xff);
  header[27] = (uint8_t)((sampleRate >> 24) & 0xff);
  header[28] = (uint8_t)(byteRate & 0xff);
  header[29] = (uint8_t)((byteRate >> 8) & 0xff);
  header[30] = (uint8_t)((byteRate >> 16) & 0xff);
  header[31] = (uint8_t)((byteRate >> 24) & 0xff);
  header[32] = 2; header[33] = 0;
  header[34] = 16; header[35] = 0;
  header[36] = 'd'; header[37] = 'a'; header[38] = 't'; header[39] = 'a';
  header[40] = (uint8_t)(pcmDataLen & 0xff);
  header[41] = (uint8_t)((pcmDataLen >> 8) & 0xff);
  header[42] = (uint8_t)((pcmDataLen >> 16) & 0xff);
  header[43] = (uint8_t)((pcmDataLen >> 24) & 0xff);
}
