"""Multi-provider ASR (Speech-to-Text) client supporting OpenAI-compatible, SiliconFlow, DeepSeek, Zhipu, Groq, and local Whisper."""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

import aiohttp

from providers.registry import build_ssl_context

logger = logging.getLogger("SmartDesk.ASR")


async def transcribe_wav(
    wav_bytes: bytes,
    asr_cfg: dict[str, Any],
    session: Optional[aiohttp.ClientSession] = None,
) -> str:
    """Transcribe 16kHz mono PCM WAV bytes into text using the currently active ASR config."""
    url = str(asr_cfg.get("url", "")).strip()
    provider = str(asr_cfg.get("provider", "custom")).strip().lower()
    api_key = str(asr_cfg.get("api_key", "")).strip()
    model = str(asr_cfg.get("model", "")).strip()

    if not url:
        logger.warning("[ASR] 未配置 ASR 接口地址")
        return ""

    headers: dict[str, str] = {}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    form = aiohttp.FormData()
    if provider == "zhipu":
        form.add_field("model", model or "glm-asr-2512")
    elif provider != "deepseek" and model:
        form.add_field("model", model)
    form.add_field("file", wav_bytes, filename="audio.wav", content_type="audio/wav")

    t0 = time.monotonic()
    owns_session = session is None
    if owns_session:
        ssl_ctx = build_ssl_context()
        connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
        session = aiohttp.ClientSession(connector=connector)

    try:
        async with session.post(
            url,
            headers=headers,
            data=form,
            timeout=aiohttp.ClientTimeout(total=10.0, connect=5.0),
        ) as resp:
            if resp.status == 200:
                data = await resp.json(content_type=None)
                text = str(data.get("text", "")).strip()
                logger.info("[ASR:%s] %.2fs -> %d chars", provider, time.monotonic() - t0, len(text))
                return text
            body = await resp.text()
            logger.error("[ASR:%s] HTTP %d: %s", provider, resp.status, body[:240])
            return ""
    except Exception as exc:
        logger.error("[ASR:%s] 异常: %s", provider, exc)
        return ""
    finally:
        if owns_session and session and not session.closed:
            await session.close()
