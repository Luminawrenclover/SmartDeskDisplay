import datetime
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gateway
from persona_manager import PersonaManager, PERSONA_PRESETS, VOICE_CATALOG, resolve_voice_from_hint


class PersonaStyleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = pathlib.Path(self.tmp.name) / 'persona.json'
        self.manager = PersonaManager(config_path=self.path)
        self.now = datetime.datetime(2026, 12, 5, 18, 9)

    def test_new_voices_persist_and_preview_does_not_change_selection(self):
        names = {'晓曼', '艾娃', '艾玛', '安德鲁', '布莱恩'}
        new_voices = [v for v in VOICE_CATALOG if v['name'] in names]
        self.assertEqual(len(new_voices), 5)
        for voice in new_voices:
            with self.subTest(voice=voice['name']):
                self.assertEqual(resolve_voice_from_hint(voice['name']), voice['id'])
                self.assertTrue(gateway.has_action_intent_for_query('用' + voice['name'] + '跟我聊'))
                self.manager.update({'voice': voice['id']})
                loaded = PersonaManager(config_path=self.path)
                self.assertEqual(loaded.get_tts_params()[0], voice['id'])
                before = loaded.get_config()
                loaded.get_tts_params({'voice': 'zh-CN-XiaoyiNeural', 'rate_pct': -6})
                self.assertEqual(loaded.get_config(), before)

    def test_personality_keeps_time_and_date_facts_and_distinct_expression(self):
        replies = []
        for preset in PERSONA_PRESETS:
            if preset['id'] == 'custom':
                continue
            self.manager.update({'persona_id': preset['id']}, apply_preset_voice=True)
            reply = self.manager.get_fast_reply('现在几点了？', self.now)
            self.assertIn('18:09', reply)
            replies.append(reply)
            date = self.manager.get_fast_reply('今天星期几', self.now)
            self.assertIn('12月5日', date)
            self.assertIn('星期六', date)
            prompt = self.manager.build_system_prompt('2026年12月5日')
            self.assertIn(preset['example_reply'], prompt)
        self.assertEqual(len(set(replies)), len(replies))

    def test_fixed_replies_do_not_swallow_combined_requests_or_custom_style(self):
        for query in ['现在几点，帮我打开微信', '几点上班', '你会什么，换成艾娃音色', '今天几号，明天有什么安排']:
            self.assertEqual(self.manager.get_fast_reply(query, self.now), '')
        self.manager.update({'custom_prompt': '像一名航海家说话'})
        self.assertEqual(self.manager.get_fast_reply('你好', self.now), '')
        self.assertEqual(self.manager.get_fast_reply('现在几点', self.now), '')
        self.manager.update({'persona_id': 'custom', 'custom_prompt': ''})
        self.assertEqual(self.manager.get_fast_reply('你好', self.now), '')

    def test_tts_preserves_short_clauses_and_bounds_long_segments(self):
        partial = '又把自己忙成这样，先歇会儿'
        self.assertEqual(gateway.pop_tts_segment(partial), ('', partial))
        complete = partial + '，我陪你慢慢来。下一句'
        sentence, rest = gateway.pop_tts_segment(complete)
        self.assertEqual(sentence, complete[:-3])
        self.assertEqual(rest, '下一句')
        text = '很长的语句' * 40 + '，结束。'
        rest = text
        output = []
        while rest:
            sent, remaining = gateway.pop_tts_segment(rest)
            if not sent:
                output.append(rest)
                break
            self.assertLessEqual(len(sent), 72)
            output.append(sent)
            rest = remaining
        self.assertEqual(''.join(output), text)

    def test_failed_persistence_preserves_effective_and_saved_persona(self):
        self.manager.update({'persona_id': 'warm'})
        before = self.manager.get_config()
        saved = self.path.read_bytes()
        with patch('persona_manager.os.replace', side_effect=OSError('disk unavailable')):
            with self.assertRaises(OSError):
                self.manager.update({'persona_id': 'sharp', 'voice': 'zh-CN-YunxiNeural'})
        self.assertEqual(self.manager.get_config(), before)
        self.assertEqual(self.path.read_bytes(), saved)
        self.assertEqual(list(self.path.parent.glob('.persona_*.tmp')), [])

    def test_same_settings_do_not_write_again_but_initial_save_persists_defaults(self):
        self.assertFalse(self.path.exists())
        self.manager.update({})
        self.assertTrue(self.path.is_file())
        with patch.object(self.manager, 'save', side_effect=AssertionError('unexpected disk write')):
            config, changed = self.manager.update({'persona_id': 'warm'})
        self.assertEqual(config['persona_id'], 'warm')
        self.assertFalse(changed)

    def test_nonfinite_and_boolean_tuning_values_keep_previous_audio_settings(self):
        for value in [float('inf'), float('-inf'), float('nan'), True, False]:
            with self.subTest(value=value):
                self.manager.update({'rate_pct': value, 'pitch_hz': value})
                self.assertEqual(self.manager.get_tts_params()[1:], ('+0%', '+0Hz'))
        self.path.write_text('{"persona_id":"sharp","rate_pct":Infinity,"pitch_hz":NaN}')
        loaded = PersonaManager(config_path=self.path)
        self.assertEqual(loaded.get_config()['persona_id'], 'sharp')
        self.assertEqual(loaded.get_tts_params()[1:], ('+0%', '+0Hz'))

    def test_corrupt_config_can_be_repaired_by_saving_current_settings(self):
        self.path.write_text('["not a config object"]')
        loaded = PersonaManager(config_path=self.path)
        loaded.update({})
        self.assertIsInstance(json.loads(self.path.read_text()), dict)


class StartupScriptTests(unittest.TestCase):
    def test_wda_reads_env_as_data_and_reports_sync_failure(self):
        # Run only temporary copies with fake build/network executables. No device is contacted.
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            script = root / 'run_wda.sh'
            script.write_text((pathlib.Path(__file__).resolve().parents[2] / 'run_wda.sh').read_text())
            project = root / '.pio/WebDriverAgent/WebDriverAgent.xcodeproj'
            project.mkdir(parents=True)
            (project / 'project.pbxproj').write_text('')
            developer = root / 'FakeXcode'
            developer.mkdir()
            python_bin = root / '.venv/bin/python3'
            python_bin.parent.mkdir(parents=True)
            python_bin.symlink_to(sys.executable)
            fakebin = root / 'bin'
            fakebin.mkdir()
            marker = root / 'must-not-execute'
            (root / '.env').write_text(
                'WDA_TEAM_ID=ABCDEFGHIJ\n'
                f'GATEWAY_TOKEN=$(touch {marker})\n'
                'VISION_PORT=8123\n'
            )
            (fakebin / 'xcrun').write_text(
                '#!/bin/sh\n'
                'echo "OfflinePhone 00008140-1111111111111111 unavailable"\n'
                'echo "OnlinePhone 00008140-0011223344556677 connected"\n'
            )
            (fakebin / 'xcodebuild').write_text('#!/bin/sh\necho "ServerURLHere->http://127.0.0.1:8100<-ServerURLHere"\n')
            (fakebin / 'curl').write_text('#!/bin/sh\nexit 22\n')
            for executable in fakebin.iterdir():
                executable.chmod(0o755)
            env = {key: value for key, value in os.environ.items()
                   if key not in {'WDA_UDID', 'WDA_TEAM_ID', 'WDA_LIB_BUNDLE_ID', 'WDA_BUNDLE_ID', 'GATEWAY_TOKEN', 'VISION_PORT'}}
            env.update({'PATH': str(fakebin) + os.pathsep + env['PATH'], 'DEVELOPER_DIR': str(developer)})
            result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(marker.exists())
            self.assertIn('目标真机 UDID:  00008140-0011223344556677', result.stdout)
            self.assertIn('地址同步失败', result.stdout)
            self.assertNotIn('已自动将 WDA_URL 同步', result.stdout)
