"""Synthesize validated speech from EdgeTTS or DeepSeek into device PCM."""
import asyncio
import json
import os

import edge_tts
import miniaudio
import websockets


async def synthesize_pcm(text, voice, rate='+0%', pitch='+0Hz', should_abort=lambda: False):
    if voice.startswith('deepseek:'):
        voice_id = voice.split(':', 1)[1]
        if voice_id not in {'stella', 'tide'}:
            raise ValueError('不支持的 DeepSeek 音色')
        key = os.environ.get('DEEPSEEK_API_KEY', '').strip()
        if not key:
            raise ValueError('DeepSeek 音色需要 DEEPSEEK_API_KEY')
        # Wait for a successful finish event. A connection ending after partial
        # audio must not sound like a complete answer or confirmation.
        async def receive():
            audio = bytearray()
            async with websockets.connect(
                f'wss://api.deepseek.com/v1/tools/tts?voice_id={voice_id}&format=pcm',
                additional_headers={'Authorization': 'Bearer ' + key},
                open_timeout=5, close_timeout=2, max_size=2 * 1024 * 1024,
            ) as ws:
                await ws.send(json.dumps({'event': 'text', 'text': text}, ensure_ascii=False))
                await ws.send(json.dumps({'event': 'finish_text'}))
                async for chunk in ws:
                    if should_abort():
                        return b''
                    if isinstance(chunk, bytes):
                        audio.extend(chunk)
                        if len(audio) > 8 * 1024 * 1024:
                            raise ValueError('合成语音过长')
                        continue
                    event = json.loads(chunk)
                    if event.get('event') == 'finish':
                        if event.get('code') != 'success' or not audio or len(audio) % 2:
                            raise ValueError('DeepSeek 语音合成未完成')
                        return bytes(audio)
                raise ValueError('DeepSeek 语音连接中断，未收到完成标记')
        source = await asyncio.wait_for(receive(), timeout=25)
        if not source or should_abort():
            return b''
        return bytes(miniaudio.convert_frames(
            miniaudio.SampleFormat.SIGNED16, 1, 24000, source,
            miniaudio.SampleFormat.SIGNED16, 1, 16000,
        ))

    audio = bytearray()
    async for chunk in edge_tts.Communicate(text, voice, rate=rate, pitch=pitch).stream():
        if should_abort():
            return b''
        if chunk['type'] == 'audio':
            audio.extend(chunk['data'])
    if not audio or should_abort():
        return b''
    decoded = miniaudio.decode(bytes(audio), nchannels=1, sample_rate=16000,
                              output_format=miniaudio.SampleFormat.SIGNED16)
    return bytes(decoded.samples)
