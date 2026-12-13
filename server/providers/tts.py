"""Multi-provider TTS engine: EdgeTTS (free default), DeepSeek TTS, and OpenAI-compatible /audio/speech.

Supports both:
- 16kHz 16-bit mono PCM output for ESP32 streaming
- Browser-playable MP3/WAV output for instant Web Console voice preview (no hardware needed)
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import wave
from typing import Any, Callable, Optional

import aiohttp
import edge_tts
import miniaudio
import websockets

from providers.registry import build_ssl_context

logger = logging.getLogger("SmartDesk.TTS")


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


async def _synthesize_edge_mp3(
    text: str,
    voice: str,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    should_abort: Callable[[], bool] = lambda: False,
) -> bytes:
    async def _attempt() -> bytes:
        audio = bytearray()
        async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
            if should_abort():
                return b""
            if chunk.get("type") == "audio":
                audio.extend(chunk["data"])
        return bytes(audio)

    last_err: Optional[Exception] = None
    for attempt in range(2):
        if should_abort():
            return b""
        try:
            data = await asyncio.wait_for(_attempt(), timeout=15.0)
            if data or should_abort():
                return data
            last_err = RuntimeError("EdgeTTS returned empty audio stream")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            last_err = exc
            if attempt == 0 and not should_abort():
                logger.warning("[TTS] EdgeTTS 第 1 次合成失败 (%s)，自动重试...", exc)
                await asyncio.sleep(0.25)
    if last_err is not None:
        raise last_err
    return b""


async def _synthesize_deepseek_pcm16(
    text: str,
    voice_id: str,
    api_key: str,
    should_abort: Callable[[], bool] = lambda: False,
) -> bytes:
    if voice_id not in {"stella", "tide"}:
        raise ValueError("不支持的 DeepSeek 音色")
    key = (api_key or os.environ.get("DEEPSEEK_API_KEY", "")).strip()
    if not key:
        raise ValueError("DeepSeek 音色需要配置 DeepSeek API Key")

    async def receive() -> bytes:
        audio = bytearray()
        ssl_ctx = build_ssl_context()
        connect_kwargs: dict[str, Any] = {
            "additional_headers": {"Authorization": "Bearer " + key},
            "open_timeout": 6,
            "close_timeout": 2,
            "max_size": 2 * 1024 * 1024,
        }
        if ssl_ctx is not None:
            connect_kwargs["ssl"] = ssl_ctx
        async with websockets.connect(
            f"wss://api.deepseek.com/v1/tools/tts?voice_id={voice_id}&format=pcm",
            **connect_kwargs,
        ) as ws:
            await ws.send(json.dumps({"event": "text", "text": text}, ensure_ascii=False))
            await ws.send(json.dumps({"event": "finish_text"}))
            async for chunk in ws:
                if should_abort():
                    return b""
                if isinstance(chunk, bytes):
                    audio.extend(chunk)
                    if len(audio) > 8 * 1024 * 1024:
                        raise ValueError("合成语音过长")
                    continue
                event = json.loads(chunk)
                if event.get("event") == "finish":
                    if event.get("code") != "success" or not audio or len(audio) % 2:
                        raise ValueError("DeepSeek 语音合成未完成")
                    return bytes(audio)
            raise ValueError("DeepSeek 语音连接中断，未收到完成标记")

    source = await asyncio.wait_for(receive(), timeout=25)
    if not source or should_abort():
        return b""
    return bytes(
        miniaudio.convert_frames(
            miniaudio.SampleFormat.SIGNED16,
            1,
            24000,
            source,
            miniaudio.SampleFormat.SIGNED16,
            1,
            16000,
        )
    )


async def _synthesize_openai_compatible(
    text: str,
    voice: str,
    tts_cfg: dict[str, Any],
    should_abort: Callable[[], bool] = lambda: False,
) -> bytes:
    """Call OpenAI /audio/speech compatible TTS (OpenAI, Kokoro-FastAPI, FishAudio, CosyVoice, GPT-SoVITS)."""
    base_url = str(tts_cfg.get("base_url", "")).strip() or "https://api.openai.com/v1/audio/speech"
    if not base_url.endswith("/audio/speech") and base_url.endswith("/v1"):
        base_url = base_url + "/audio/speech"
    api_key = str(tts_cfg.get("api_key", "")).strip()
    model = str(tts_cfg.get("model", "")).strip() or "tts-1"
    voice_name = voice.split(":", 1)[1] if ":" in voice else (voice or "alloy")

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    payload = {
        "model": model,
        "input": text,
        "voice": voice_name,
        "response_format": "mp3",
    }
    ssl_ctx = build_ssl_context()
    connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
    async with aiohttp.ClientSession(connector=connector) as session:
        async with session.post(
            base_url,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=20.0, connect=6.0),
        ) as resp:
            if should_abort():
                return b""
            if resp.status != 200:
                err = await resp.text()
                raise ValueError(f"TTS HTTP {resp.status}: {err[:200]}")
            return await resp.read()


async def synthesize_pcm(
    text: str,
    voice: str,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    should_abort: Callable[[], bool] = lambda: False,
    tts_cfg: Optional[dict[str, Any]] = None,
) -> bytes:
    """Synthesize text into 16kHz 16-bit mono PCM bytes for ESP32 playback."""
    cfg = tts_cfg or {}
    provider = str(cfg.get("provider", "edge_tts")).strip().lower()

    if voice.startswith("deepseek:"):
        voice_id = voice.split(":", 1)[1]
        ds_key = str(cfg.get("deepseek_api_key") or cfg.get("api_key") or "").strip()
        return await _synthesize_deepseek_pcm16(text, voice_id, ds_key, should_abort=should_abort)

    if voice.startswith("openai:") or (provider == "openai_compatible" and not voice.endswith("Neural")):
        mp3_bytes = await _synthesize_openai_compatible(text, voice, cfg, should_abort=should_abort)
        if not mp3_bytes or should_abort():
            return b""
        decoded = miniaudio.decode(
            mp3_bytes,
            nchannels=1,
            sample_rate=16000,
            output_format=miniaudio.SampleFormat.SIGNED16,
        )
        return bytes(decoded.samples)

    try:
        mp3_bytes = await _synthesize_edge_mp3(text, voice, rate=rate, pitch=pitch, should_abort=should_abort)
    except Exception as edge_err:
        ds_key = str(cfg.get("deepseek_api_key") or os.environ.get("DEEPSEEK_API_KEY", "")).strip()
        if ds_key and not should_abort():
            logger.warning("[TTS] EdgeTTS 连续失败 (%s)，自动降级 DeepSeek 音色兜底...", edge_err)
            return await _synthesize_deepseek_pcm16(text, "stella", ds_key, should_abort=should_abort)
        raise
    if not mp3_bytes or should_abort():
        return b""
    decoded = miniaudio.decode(
        mp3_bytes,
        nchannels=1,
        sample_rate=16000,
        output_format=miniaudio.SampleFormat.SIGNED16,
    )
    return bytes(decoded.samples)


async def synthesize_browser_audio(
    text: str,
    voice: str,
    rate: str = "+0%",
    pitch: str = "+0Hz",
    tts_cfg: Optional[dict[str, Any]] = None,
) -> tuple[bytes, str]:
    """Synthesize audio directly playable in browser <audio> element. Returns (bytes, mime_type)."""
    cfg = tts_cfg or {}
    provider = str(cfg.get("provider", "edge_tts")).strip().lower()

    if voice.startswith("deepseek:"):
        ds_key = str(cfg.get("deepseek_api_key") or cfg.get("api_key") or "").strip()
        pcm = await _synthesize_deepseek_pcm16(text, voice.split(":", 1)[1], ds_key)
        if not pcm:
            raise ValueError("合成结果为空")
        return pcm16_to_wav(pcm, sample_rate=16000), "audio/wav"

    if voice.startswith("openai:") or (provider == "openai_compatible" and not voice.endswith("Neural")):
        mp3 = await _synthesize_openai_compatible(text, voice, cfg)
        if not mp3:
            raise ValueError("合成结果为空")
        return mp3, "audio/mpeg"

    mp3 = await _synthesize_edge_mp3(text, voice, rate=rate, pitch=pitch)
    if not mp3:
        raise ValueError("EdgeTTS 合成结果为空")
    return mp3, "audio/mpeg"
