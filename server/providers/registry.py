"""Built-in provider templates and live connectivity tester for LLM, VLM, ASR, and TTS."""
from __future__ import annotations

import ssl
import time
from typing import Any, Optional

import aiohttp

try:
    import certifi
except ImportError:
    certifi = None


def build_ssl_context() -> Optional[ssl.SSLContext]:
    """Use certifi CA bundle when available to avoid macOS Python SSL errors."""
    if certifi is not None:
        return ssl.create_default_context(cafile=certifi.where())
    return None


LLM_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "deepseek",
        "name": "DeepSeek 深度求索",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "models": ["deepseek-chat", "deepseek-flash", "deepseek-reasoner"],
        "vision_models": ["deepseek-flash"],
        "needs_api_key": True,
        "doc_url": "https://platform.deepseek.com/api_keys",
        "hint": "性价比极高；deepseek-flash 支持对话+视觉+OCR",
    },
    {
        "id": "zhipu",
        "name": "智谱 AI (BigModel)",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "default_model": "glm-4-flash",
        "models": ["glm-4-flash", "glm-4-air", "glm-4-plus", "glm-4.5-air"],
        "vision_models": ["glm-4v-flash", "glm-4.5v", "glm-4v-plus-0111"],
        "needs_api_key": True,
        "doc_url": "https://open.bigmodel.cn/",
        "hint": "glm-4-flash / glm-4v-flash 免费或极低价，上手快",
    },
    {
        "id": "qwen",
        "name": "阿里云百炼 (通义千问)",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "default_model": "qwen-plus",
        "models": ["qwen-turbo", "qwen-plus", "qwen-max"],
        "vision_models": ["qwen-vl-plus", "qwen-vl-max"],
        "needs_api_key": True,
        "doc_url": "https://bailian.console.aliyun.com/",
        "hint": "国内低延迟，中文口语自然，支持 OpenAI 兼容协议",
    },
    {
        "id": "siliconflow",
        "name": "硅基流动 (SiliconFlow)",
        "base_url": "https://api.siliconflow.cn/v1",
        "default_model": "Qwen/Qwen2.5-7B-Instruct",
        "models": [
            "Qwen/Qwen2.5-7B-Instruct",
            "deepseek-ai/DeepSeek-V3",
            "THUDM/glm-4-9b-chat",
        ],
        "vision_models": ["Qwen/Qwen2.5-VL-72B-Instruct", "Pro/Qwen/Qwen2.5-VL-7B-Instruct"],
        "needs_api_key": True,
        "doc_url": "https://cloud.siliconflow.cn/",
        "hint": "注册送额度，一个 Key 同时搞定 LLM + SenseVoice 语音识别",
    },
    {
        "id": "doubao",
        "name": "火山方舟 (豆包)",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "default_model": "doubao-1-5-pro-32k-250115",
        "models": ["doubao-1-5-pro-32k-250115", "doubao-1-5-lite-32k-250115"],
        "vision_models": ["doubao-1-5-vision-pro-32k-250115"],
        "needs_api_key": True,
        "doc_url": "https://console.volcengine.com/ark",
        "hint": "也可直接填你的推理接入点 Endpoint ID (ep-...)",
    },
    {
        "id": "openai",
        "name": "OpenAI",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "models": ["gpt-4o-mini", "gpt-4o", "gpt-4.1-mini"],
        "vision_models": ["gpt-4o-mini", "gpt-4o"],
        "needs_api_key": True,
        "doc_url": "https://platform.openai.com/api-keys",
        "hint": "标准 OpenAI 接口，支持中转 Base URL",
    },
    {
        "id": "openrouter",
        "name": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4o-mini",
        "models": ["openai/gpt-4o-mini", "google/gemini-2.0-flash-001", "deepseek/deepseek-chat"],
        "vision_models": ["openai/gpt-4o-mini", "google/gemini-2.0-flash-001"],
        "needs_api_key": True,
        "doc_url": "https://openrouter.ai/keys",
        "hint": "聚合全球主流大模型，一个 Key 随意切换",
    },
    {
        "id": "ollama",
        "name": "Ollama (本地免费)",
        "base_url": "http://127.0.0.1:11434/v1",
        "default_model": "qwen2.5:7b",
        "models": ["qwen2.5:7b", "qwen2.5:14b", "llama3.2", "gemma3:4b"],
        "vision_models": ["llama3.2-vision", "qwen2.5vl:7b"],
        "needs_api_key": False,
        "doc_url": "https://ollama.com/",
        "hint": "完全本地运行，零费用无需 API Key",
    },
    {
        "id": "custom",
        "name": "自定义 OpenAI 兼容接口",
        "base_url": "",
        "default_model": "",
        "models": [],
        "vision_models": [],
        "needs_api_key": True,
        "doc_url": "",
        "hint": "支持 OneAPI / NewAPI / vLLM / LM Studio 等任何兼容服务",
    },
]

ASR_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "siliconflow",
        "name": "硅基流动 SenseVoice (推荐 · 免费额度高)",
        "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
        "default_model": "FunAudioLLM/SenseVoiceSmall",
        "needs_api_key": True,
        "hint": "中文语音识别速度快、准确率高，个人日常使用几乎零成本",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek ASR",
        "base_url": "https://api.deepseek.com/v1/tools/asr",
        "default_model": "",
        "needs_api_key": True,
        "hint": "复用 DEEPSEEK_API_KEY，无需填写模型名",
    },
    {
        "id": "zhipu",
        "name": "智谱 GLM-ASR",
        "base_url": "https://open.bigmodel.cn/api/paas/v4/audio/transcriptions",
        "default_model": "glm-asr-2512",
        "needs_api_key": True,
        "hint": "复用智谱 API Key，使用 glm-asr-2512",
    },
    {
        "id": "openai",
        "name": "OpenAI Whisper",
        "base_url": "https://api.openai.com/v1/audio/transcriptions",
        "default_model": "whisper-1",
        "needs_api_key": True,
        "hint": "标准 Whisper API",
    },
    {
        "id": "groq",
        "name": "Groq Whisper (极速免费层)",
        "base_url": "https://api.groq.com/openai/v1/audio/transcriptions",
        "default_model": "whisper-large-v3-turbo",
        "needs_api_key": True,
        "hint": "毫秒级推理，海外网络延迟极低",
    },
    {
        "id": "custom",
        "name": "自定义 / 本地 Whisper API (免费离线)",
        "base_url": "http://127.0.0.1:8080/v1/audio/transcriptions",
        "default_model": "Systran/faster-whisper-small",
        "needs_api_key": False,
        "hint": "兼容 faster-whisper-server / speaches / localai / Docker 离线 ASR",
    },
]

TTS_PROVIDERS: list[dict[str, Any]] = [
    {
        "id": "edge_tts",
        "name": "微软 EdgeTTS (默认 · 免费免 Key)",
        "base_url": "",
        "default_model": "",
        "needs_api_key": False,
        "hint": "开箱即用，内置 18 种普通话/方言/粤语/多语言高自然度音色",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek 原生音色 (Stella / Tide)",
        "base_url": "wss://api.deepseek.com/v1/tools/tts",
        "default_model": "",
        "needs_api_key": True,
        "hint": "支持星澜 Stella 女声与潮汐 Tide 男声，可复用 DeepSeek API Key",
    },
    {
        "id": "openai_compatible",
        "name": "OpenAI 兼容 TTS (OpenAI / Kokoro / Fish / CosyVoice)",
        "base_url": "https://api.openai.com/v1/audio/speech",
        "default_model": "tts-1",
        "needs_api_key": False,
        "hint": "支持 OpenAI TTS 或本地免费 Kokoro-FastAPI / GPT-SoVITS / CosyVoice 接口",
    },
]


def normalize_chat_completions_url(base_url: str) -> str:
    url = (base_url or "").strip().rstrip("/")
    if not url:
        return ""
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


def resolve_effective_llm(settings: dict[str, Any]) -> dict[str, Any]:
    llm = dict(settings.get("llm", {}))
    url = normalize_chat_completions_url(llm.get("base_url", ""))
    provider = str(llm.get("provider", "deepseek")).strip().lower()
    model = str(llm.get("model", "")).strip()
    extra_options: dict[str, Any] = {}
    if llm.get("disable_thinking", True) and (
        provider == "deepseek" or "4.5" in model or "thinking" in model or "qwen3" in model.lower()
    ):
        if provider in {"deepseek", "zhipu"}:
            extra_options["thinking"] = {"type": "disabled"}
    return {
        "provider": provider,
        "base_url": llm.get("base_url", "").strip(),
        "chat_url": url,
        "api_key": str(llm.get("api_key", "")).strip(),
        "model": model,
        "max_tokens": int(llm.get("max_tokens", 256) or 256),
        "extra_options": extra_options,
    }


def resolve_effective_vlm(settings: dict[str, Any]) -> dict[str, Any]:
    vlm = dict(settings.get("vlm", {}))
    llm = resolve_effective_llm(settings)
    use_llm = bool(vlm.get("use_llm_credentials", True))
    provider = llm["provider"] if use_llm else str(vlm.get("provider", "deepseek")).strip().lower()
    base_url = llm["base_url"] if use_llm else str(vlm.get("base_url", "")).strip()
    api_key = llm["api_key"] if use_llm else (str(vlm.get("api_key", "")).strip() or llm["api_key"])
    model = str(vlm.get("model", "")).strip() or llm["model"]
    extra_options: dict[str, Any] = {}
    if provider in {"deepseek", "zhipu"} and (provider == "deepseek" or "4.5" in model):
        extra_options["thinking"] = {"type": "disabled"}
    return {
        "enabled": bool(vlm.get("enabled", True)),
        "provider": provider,
        "base_url": base_url,
        "chat_url": normalize_chat_completions_url(base_url),
        "api_key": api_key,
        "model": model,
        "fallback_model": str(vlm.get("fallback_model", "")).strip(),
        "extra_options": extra_options,
    }


def resolve_effective_asr(settings: dict[str, Any]) -> dict[str, Any]:
    asr = dict(settings.get("asr", {}))
    llm = settings.get("llm", {})
    provider = str(asr.get("provider", "siliconflow")).strip().lower()
    api_key = str(asr.get("api_key", "")).strip()
    if not api_key and asr.get("use_llm_key"):
        api_key = str(llm.get("api_key", "")).strip()
    if not api_key and provider == str(llm.get("provider", "")).strip().lower():
        api_key = str(llm.get("api_key", "")).strip()
    base_url = str(asr.get("base_url", "")).strip()
    if not base_url:
        preset = next((p for p in ASR_PROVIDERS if p["id"] == provider), None)
        if preset:
            base_url = preset["base_url"]
    return {
        "provider": provider,
        "url": base_url,
        "api_key": api_key,
        "model": str(asr.get("model", "")).strip(),
    }


def resolve_effective_tts(settings: dict[str, Any]) -> dict[str, Any]:
    tts = dict(settings.get("tts", {}))
    llm = settings.get("llm", {})
    provider = str(tts.get("provider", "edge_tts")).strip().lower()
    api_key = str(tts.get("api_key", "")).strip()
    llm_deepseek_key = (
        str(llm.get("api_key", "")).strip()
        if str(llm.get("provider", "")).strip().lower() == "deepseek"
        else ""
    )
    if not api_key and provider == "deepseek" and llm_deepseek_key:
        api_key = llm_deepseek_key
    return {
        "provider": provider,
        "base_url": str(tts.get("base_url", "")).strip(),
        "api_key": api_key,
        "deepseek_api_key": api_key if provider == "deepseek" else llm_deepseek_key,
        "model": str(tts.get("model", "")).strip(),
        "voice": str(tts.get("voice", "zh-CN-XiaoxiaoNeural")).strip(),
    }


def get_presets_payload() -> dict[str, Any]:
    return {
        "llm": LLM_PROVIDERS,
        "asr": ASR_PROVIDERS,
        "tts": TTS_PROVIDERS,
    }


async def test_llm_connection(base_url: str, api_key: str, model: str, provider: str = "custom") -> dict[str, Any]:
    """Send a minimal chat completion ping to verify credentials and model availability."""
    chat_url = normalize_chat_completions_url(base_url)
    if not chat_url:
        return {"ok": False, "error": "请先填写接口 Base URL"}
    if not model:
        return {"ok": False, "error": "请先填写模型名称"}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload: dict[str, Any] = {
        "model": model,
        "messages": [{"role": "user", "content": "回复OK"}],
        "max_tokens": 8,
        "stream": False,
    }
    if provider in {"deepseek", "zhipu"}:
        payload["thinking"] = {"type": "disabled"}

    t0 = time.monotonic()
    ssl_ctx = build_ssl_context()
    try:
        connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
        async with aiohttp.ClientSession(connector=connector) as session:
            async with session.post(
                chat_url,
                headers=headers,
                json=payload,
                timeout=aiohttp.ClientTimeout(total=15.0, connect=6.0),
            ) as resp:
                elapsed_ms = int((time.monotonic() - t0) * 1000)
                text = await resp.text()
                if resp.status == 200:
                    reply = ""
                    try:
                        data = await resp.json(content_type=None)
                        reply = data["choices"][0]["message"]["content"].strip()
                    except Exception:
                        pass
                    return {"ok": True, "latency_ms": elapsed_ms, "reply": reply[:60], "model": model}
                return {
                    "ok": False,
                    "latency_ms": elapsed_ms,
                    "status": resp.status,
                    "error": f"HTTP {resp.status}: {text[:220]}",
                }
    except Exception as exc:
        return {"ok": False, "error": f"连接失败: {exc}"}
