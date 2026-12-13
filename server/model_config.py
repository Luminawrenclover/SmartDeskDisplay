"""Provider settings shared by gateway and phone vision (load .env first)."""
import os
import io
import shutil
import subprocess
import wave


class ModelConfig:
    def __init__(self, env=None):
        env = os.environ if env is None else env
        self.provider = env.get('AI_PROVIDER', 'zhipu').strip().lower()
        if self.provider not in {'deepseek', 'zhipu'}:
            raise ValueError('AI_PROVIDER must be deepseek or zhipu')
        deepseek = self.provider == 'deepseek'
        self.key = env.get('DEEPSEEK_API_KEY' if deepseek else 'ZHIPU_API_KEY', '').strip()
        self.chat_url = ('https://api.deepseek.com/chat/completions' if deepseek
                         else 'https://open.bigmodel.cn/api/paas/v4/chat/completions')
        self.llm = env.get('LLM_MODEL', 'deepseek-flash' if deepseek else 'glm-4-flash').strip()
        self.vision = env.get('VLM_MODEL', 'deepseek-flash' if deepseek else 'glm-4.5v').strip()
        self.ocr = env.get('OCR_MODEL', 'deepseek-flash' if deepseek else 'glm-4v-flash').strip()
        self.fallback = env.get('VLM_FALLBACK_MODEL', '' if deepseek else 'glm-4v-plus-0111').strip()
        self.asr_provider = env.get('ASR_PROVIDER', self.provider).strip().lower()
        if self.asr_provider not in {'deepseek', 'zhipu'}:
            raise ValueError('ASR_PROVIDER must be deepseek or zhipu')
        self.asr_key = env.get('DEEPSEEK_API_KEY' if self.asr_provider == 'deepseek' else 'ZHIPU_API_KEY', '').strip()
        self.asr_url = ('https://api.deepseek.com/v1/tools/asr' if self.asr_provider == 'deepseek'
                        else 'https://open.bigmodel.cn/api/paas/v4/audio/transcriptions')
        if deepseek:
            # A text-only model must never silently replace the visual model.
            if any(m and m != 'deepseek-flash' for m in (self.vision, self.ocr, self.fallback)):
                raise ValueError('DeepSeek vision/OCR requires deepseek-flash; clear incompatible VLM_FALLBACK_MODEL')

    def chat_options(self, model):
        if self.provider == 'deepseek' or '4.5' in model or 'thinking' in model:
            # Keeps voice latency bounded; also avoids missing reasoning_content
            # when replaying tool calls in a non-thinking conversation.
            return {'thinking': {'type': 'disabled'}}
        return {}


def browser_audio_to_wav(audio: bytes) -> bytes:
    """Normalize browser WebM/MP4/Opus to ASR's supported PCM WAV format."""
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        raise ValueError('网页语音需要 ffmpeg 转换为 PCM WAV，请先安装 ffmpeg')
    result = subprocess.run(
        [ffmpeg, '-nostdin', '-v', 'error', '-i', 'pipe:0', '-t', '121',
         '-vn', '-ac', '1', '-ar', '16000', '-c:a', 'pcm_s16le', '-f', 'wav', 'pipe:1'],
        input=audio, capture_output=True, timeout=10,
    )
    if result.returncode or len(result.stdout) <= 44:
        raise ValueError('无法解码网页录音，请重新录制')
    # A pipe-produced WAV may use unknown length markers. Repack it with exact
    # sizes so providers can validate the duration and PCM format consistently.
    with wave.open(io.BytesIO(result.stdout), 'rb') as source:
        pcm = source.readframes(120 * 16000 + 1)
    if len(pcm) > 120 * 16000 * 2:
        raise ValueError('网页录音不能超过 120 秒，请缩短录音')
    output = io.BytesIO()
    with wave.open(output, 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16000)
        target.writeframes(pcm)
    return output.getvalue()
