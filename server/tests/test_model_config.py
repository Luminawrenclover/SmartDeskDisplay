import io
import pathlib
import sys
import unittest
import wave
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from model_config import ModelConfig, browser_audio_to_wav


class ModelConfigTests(unittest.TestCase):
    def test_deepseek_routes_all_models_and_asr_to_matching_credentials(self):
        c = ModelConfig({'AI_PROVIDER': 'deepseek', 'DEEPSEEK_API_KEY': 'deep-key', 'ZHIPU_API_KEY': 'old-key'})
        self.assertEqual(c.key, 'deep-key')
        self.assertEqual(c.asr_key, 'deep-key')
        self.assertEqual(c.chat_url, 'https://api.deepseek.com/chat/completions')
        self.assertEqual(c.asr_url, 'https://api.deepseek.com/v1/tools/asr')
        self.assertEqual((c.llm, c.vision, c.ocr, c.fallback), ('deepseek-flash', 'deepseek-flash', 'deepseek-flash', ''))
        self.assertEqual(c.chat_options(c.llm), {'thinking': {'type': 'disabled'}})

    def test_legacy_defaults_and_explicit_empty_fallback(self):
        c = ModelConfig({'ZHIPU_API_KEY': 'legacy'})
        self.assertEqual(c.llm, 'glm-4-flash')
        self.assertEqual(c.key, c.asr_key)
        self.assertEqual(c.chat_options(c.llm), {})
        self.assertEqual(ModelConfig({'VLM_FALLBACK_MODEL': ''}).fallback, '')

    def test_asr_can_use_its_own_provider_without_leaking_chat_key(self):
        c = ModelConfig({'AI_PROVIDER': 'deepseek', 'ASR_PROVIDER': 'zhipu', 'DEEPSEEK_API_KEY': 'new', 'ZHIPU_API_KEY': 'old'})
        self.assertEqual((c.key, c.asr_key), ('new', 'old'))
        self.assertIn('bigmodel.cn', c.asr_url)

    def test_rejects_text_only_or_cross_provider_visual_fallback(self):
        for field in ['VLM_MODEL', 'OCR_MODEL', 'VLM_FALLBACK_MODEL']:
            for value in ['deepseek-v4-pro', 'glm-4v-flash']:
                with self.assertRaises(ValueError):
                    ModelConfig({'AI_PROVIDER': 'deepseek', field: value})
        with self.assertRaises(ValueError):
            ModelConfig({'AI_PROVIDER': 'unknown'})

    def test_browser_audio_is_repacked_with_exact_pcm_wav_lengths(self):
        out = io.BytesIO()
        with wave.open(out, 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(b'\x00\x00' * 1600)
        with patch('model_config.shutil.which', return_value='/ffmpeg'), \
             patch('model_config.subprocess.run', return_value=SimpleNamespace(returncode=0, stdout=out.getvalue())):
            result = browser_audio_to_wav(b'browser recording')
        with wave.open(io.BytesIO(result)) as w:
            self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()), (1, 2, 16000, 1600))

    def test_invalid_browser_audio_stops_before_asr(self):
        with patch('model_config.shutil.which', return_value='/ffmpeg'), \
             patch('model_config.subprocess.run', return_value=SimpleNamespace(returncode=1, stdout=b'')):
            with self.assertRaises(ValueError):
                browser_audio_to_wav(b'corrupt')
