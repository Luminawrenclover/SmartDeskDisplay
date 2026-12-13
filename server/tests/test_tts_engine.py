import asyncio
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import tts_engine as tts
from persona_manager import PersonaManager, resolve_voice_from_hint


class Socket:
    def __init__(self, chunks):
        self.chunks = chunks
        self.sent = []
        self.closed = False
        self.entered = asyncio.Event()

    async def __aenter__(self):
        self.entered.set()
        return self

    async def __aexit__(self, *args):
        self.closed = True

    async def send(self, text):
        self.sent.append(json.loads(text))

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


class TTSEngineTests(unittest.IsolatedAsyncioTestCase):
    async def test_successful_speech_resamples_24k_pcm_to_device_16k(self):
        ws = Socket([b'\x00\x00' * 2400, json.dumps({'event': 'finish', 'code': 'success'})])
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test'}), patch.object(tts.websockets, 'connect', return_value=ws) as connect:
            pcm = await tts.synthesize_pcm('测试', 'deepseek:stella')
        self.assertTrue(ws.closed)
        self.assertTrue(pcm)
        self.assertLessEqual(abs(len(pcm) - 3200), 4)
        self.assertEqual(ws.sent, [{'event': 'text', 'text': '测试'}, {'event': 'finish_text'}])
        self.assertNotIn('test', connect.call_args.args[0])
        self.assertEqual(connect.call_args.kwargs['additional_headers']['Authorization'], 'Bearer test')

    async def test_partial_audio_is_never_played_as_complete_speech(self):
        for finish in [[], [json.dumps({'event': 'finish', 'code': 'service_error'})]]:
            ws = Socket([b'\x00\x00' * 2400] + finish)
            with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test'}), patch.object(tts.websockets, 'connect', return_value=ws):
                with self.assertRaises(ValueError):
                    await tts.synthesize_pcm('测试', 'deepseek:tide')
                self.assertTrue(ws.closed)

    async def test_cancelled_synthesis_closes_connection(self):
        class WaitingSocket(Socket):
            async def __aiter__(self):
                await asyncio.Event().wait()
                yield b''
        ws = WaitingSocket([])
        with patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'test'}), patch.object(tts.websockets, 'connect', return_value=ws):
            task = asyncio.create_task(tts.synthesize_pcm('测试', 'deepseek:tide'))
            await ws.entered.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(ws.closed)

    def test_fixed_voice_tuning_is_truthful_without_changing_preview_selection(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = PersonaManager(config_path=pathlib.Path(tmp) / 'persona.json')
            before = manager.get_config()
            params = manager.get_tts_params({'voice': 'deepseek:tide', 'rate_pct': 25, 'pitch_hz': 8})
            self.assertEqual(params, ('deepseek:tide', '+0%', '+0Hz'))
            self.assertEqual(manager.get_config(), before)
            manager.update({'voice': 'deepseek:stella', 'rate_pct': 25, 'pitch_hz': 8})
            loaded = PersonaManager(config_path=manager.config_path)
            self.assertEqual(loaded.get_tts_params(), ('deepseek:stella', '+0%', '+0Hz'))
        self.assertEqual(resolve_voice_from_hint('用 Stella 跟我聊'), 'deepseek:stella')
        self.assertEqual(resolve_voice_from_hint('换成潮汐'), 'deepseek:tide')
