import asyncio
import datetime
import json
import pathlib
import sys
import types
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gateway


class Request:
    headers = {'Authorization': 'Bearer ' + 't' * 32}
    def __init__(self, data): self.data = data
    async def json(self): return self.data


class GatewayResilienceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ws = types.SimpleNamespace(remote_address=('127.0.0.1', 123), send=AsyncMock())
        self.session = gateway.ClientSession(self.ws)

    def test_history_stays_bounded_on_all_turns(self):
        for i in range(100): self.session.remember_turn(str(i), '回答')
        self.assertEqual(len(self.session.chat_history), 12)
        self.assertEqual(self.session.chat_history[0]['content'], '94')

    async def test_phone_goal_preserves_user_steps_and_speaks_actual_outcome(self):
        query = '打开设置然后搜显示与亮度'
        call = {'index': 0, 'function': {'name': 'control_iphone_vision',
                                        'arguments': json.dumps({'goal': '打开设置'})}}
        class Response:
            status = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            @property
            def content(self):
                async def stream():
                    delta = {'choices': [{'delta': {'tool_calls': [call]}}]}
                    yield f'data: {json.dumps(delta)}\n'.encode()
                    yield b'data: [DONE]\n'
                return stream()

        http = types.SimpleNamespace(post=lambda *args, **kwargs: Response())
        result = {'status': 'error', 'message': '没有找到搜索框', 'steps': [{'private': 'ignored'}]}
        self.session.execute_iphone_vision_goal = AsyncMock(return_value=result)
        self.session.synthesize_reply_pcm = AsyncMock(return_value=bytes(320))
        with patch.object(gateway, 'get_provider_session', AsyncMock(return_value=http)), \
             patch.object(gateway.PERSONA_MANAGER, 'get_fast_reply', return_value=''):
            await self.session.process_user_query(query)
        self.session.execute_iphone_vision_goal.assert_awaited_once_with(query, confirmed=False, confirm_token='')
        self.session.synthesize_reply_pcm.assert_awaited_once_with('没有找到搜索框')
        self.assertEqual(self.session.chat_history[-1]['content'], '没有找到搜索框')
        with patch.object(gateway.time, 'time', return_value=999):
            self.session.remember_turn('搜索', '完成')
        self.assertEqual(self.session.last_query_time, 999)

    async def test_new_pipeline_waits_for_cancelled_pipeline_cleanup(self):
        events = []
        started = asyncio.Event()
        async def old():
            started.set()
            try: await asyncio.Event().wait()
            finally:
                await asyncio.sleep(.01)
                events.append('old-cleaned')
        async def new(): events.append('new-started')
        self.session.active_task = asyncio.create_task(old())
        await started.wait()
        await self.session.start_active_task(new)
        await self.session.active_task
        self.assertEqual(events, ['old-cleaned', 'new-started'])

    async def test_transport_metadata_cannot_override_ack_identity(self):
        task = asyncio.create_task(self.session.request_device_action({'action': 'status', 'request_id': 'bad', 'type': 'bad', 'command': 'clear_schedule'}))
        await asyncio.sleep(0)
        message = json.loads(self.ws.send.call_args.args[0])
        self.assertEqual(message['type'], 'iot')
        self.assertEqual(message['command'], 'iphone_action')
        self.assertNotEqual(message['request_id'], 'bad')
        self.session.complete_device_request({'request_id': message['request_id'], 'status': 'ok'})
        await task
        self.assertEqual(self.session.device_requests, {})

    def test_invalid_model_calls_cannot_become_destructive_empty_calls(self):
        for name, args in [('clear_schedule', '{'), ('unknown', '{}'), ('set_volume', '{"volume":true}'),
                           ('switch_view', '{"view":"unknown"}'), ('add_schedule', '[]'),
                           ('control_iphone', '{"action":"open_app","command":"clear_schedule"}')]:
            with self.assertRaises((ValueError, TypeError), msg=name + args): gateway.validate_tool_call(name, args)
        self.assertEqual(gateway.validate_tool_call('clear_schedule', '{}'), {})

    def test_weekdays_and_relative_dates_are_consistent_with_creation(self):
        now = datetime.datetime(2026, 12, 5)  # Saturday
        tasks = [{'text': '12/05 白班'}, {'text': '12/08 夜班'}, {'text': '12/07 查房'},
                 {'text': '12/05 已完成', 'done': True}, {'text': '备注12/05 非日期前缀'}, {'text': '每天 晨跑'}]
        current = self.session.filter_tasks_by_date(tasks, '本周六', now)
        self.assertIn('12/05 白班', current)
        self.assertNotIn('已完成', current)
        self.assertNotIn('非日期前缀', current)
        self.assertIn('晨跑', current)
        self.assertIn('12/08 夜班', self.session.filter_tasks_by_date(tasks, '大后天', now))
        self.assertIn('12/07 查房', self.session.filter_tasks_by_date(tasks, '下周一', now))
        self.assertEqual(gateway.normalize_schedule_title('周六 白班', now), '12/05 白班')

    def test_missing_telemetry_does_not_fabricate_measurements(self):
        with patch.dict(sys.modules, {'psutil': None}): stats = gateway.get_system_telemetry()
        self.assertFalse(stats['available'])
        for key in ('cpu', 'mem', 'net_down', 'net_up', 'temp'): self.assertIsNone(stats[key])

    async def test_malformed_http_requests_have_no_side_effects(self):
        self.session.send_json = AsyncMock()
        with patch.object(gateway, 'GATEWAY_TOKEN', 't' * 32), patch.object(gateway, 'ACTIVE_SESSIONS', {'s': self.session}):
            for data in [None, [], {'text': 42}]:
                self.assertEqual((await gateway.handle_say(Request(data))).status, 400)
            for data in [{'clear': 'false'}, {'clear': True, 'items': [42]}, {'clear': True, 'title': 'x'*161}]:
                self.assertEqual((await gateway.handle_device_schedule(Request(data))).status, 400)
            for data in [{'voice': 42}, {'apply_preset_voice': 'false'}, {'rate_pct': True}]:
                self.assertEqual((await gateway.handle_persona_update(Request(data))).status, 400)
            for data in [{'action': 'open_app'}, {'action': 'unknown'}, {'action': 'mouse_move', 'dx': '100'}, {'action':'type_text','text':'中文'}]:
                self.assertEqual((await gateway.handle_device_action(Request(data))).status, 400)
        self.session.send_json.assert_not_awaited()
        self.ws.send.assert_not_awaited()

    async def test_preview_and_notification_do_not_interrupt_active_dialog(self):
        self.session.active_task = asyncio.create_task(asyncio.Event().wait())
        self.session.is_aborted = True
        try:
            with patch.object(gateway, 'GATEWAY_TOKEN', 't' * 32), patch.object(gateway, 'ACTIVE_SESSIONS', {'s': self.session}):
                self.assertEqual((await gateway.handle_say(Request({'text': 'test'}))).status, 409)
                self.assertEqual((await gateway.handle_persona_preview(Request({}))).status, 409)
                self.assertTrue(self.session.is_aborted)
        finally:
            self.session.active_task.cancel()
            await asyncio.gather(self.session.active_task, return_exceptions=True)

    async def test_output_failure_cleans_up_all_backpressured_pipeline_stages(self):
        class Response:
            status = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            @property
            def content(self):
                async def stream():
                    for _ in range(40):
                        yield ('data: ' + json.dumps({'choices':[{'delta':{'content':'一段测试回复。'}}]}) + '\n').encode()
                return stream()
        class Provider:
            def post(self, *args, **kwargs): return Response()
        class TTS:
            async def stream(self): yield {'type':'audio', 'data':b'mocked'}
        self.session.send_binary = AsyncMock(side_effect=ConnectionError('gone'))
        before = set(asyncio.all_tasks())
        with patch.object(gateway, 'get_provider_session', AsyncMock(return_value=Provider())), \
             patch.object(gateway.PERSONA_MANAGER, 'get_fast_reply', return_value=''), \
             patch.object(gateway.edge_tts, 'Communicate', return_value=TTS()), \
             patch.object(gateway.miniaudio, 'decode', return_value=types.SimpleNamespace(samples=b'pcm')):
            await asyncio.wait_for(self.session.process_user_query('讲个笑话'), 2)
        await asyncio.sleep(0)
        self.assertEqual(set(asyncio.all_tasks()) - before, set())

    def test_short_interjection_is_synthesized_with_the_next_phrase(self):
        self.assertEqual(gateway.pop_tts_segment('好啊！', first=True), ('', '好啊！'))
        text = '好啊！我来给你讲一个有趣的故事。然后呢'
        self.assertEqual(gateway.pop_tts_segment(text, first=True), (text[:-3], '然后呢'))

    async def test_prefetches_two_segments_and_sends_them_in_text_order(self):
        first = '好啊！我来给你讲一个有趣的故事。'
        second = '有一只小猫每天早上都会坐在窗边。'
        second_ready = asyncio.Event()

        class Response:
            status = 200

            async def __aenter__(self):
                return self

            async def __aexit__(self, *args):
                pass

            @property
            def content(self):
                async def stream():
                    for text in (first, second):
                        delta = {'choices': [{'delta': {'content': text}}]}
                        yield f'data: {json.dumps(delta)}\n'.encode()
                    yield b'data: [DONE]\n'
                return stream()

        async def synthesize(text):
            if text == first:
                await second_ready.wait()
                return b'\x01\x00'
            second_ready.set()
            return b'\x02\x00'

        http = types.SimpleNamespace(post=lambda *args, **kwargs: Response())
        self.session.synthesize_reply_pcm = AsyncMock(side_effect=synthesize)
        with patch.object(gateway, 'get_provider_session', AsyncMock(return_value=http)), \
             patch.object(gateway.PERSONA_MANAGER, 'get_fast_reply', return_value=''):
            await asyncio.wait_for(self.session.process_user_query('讲个笑话'), 2)
        packets = [call.args[0] for call in self.ws.send.await_args_list]
        starts = [json.loads(p) for p in packets if isinstance(p, str) and 'sentence_start' in p]
        self.assertEqual([(p['text'], p['pcm_bytes']) for p in starts], [(first, 2), (second, 2)])
        self.assertEqual([packet for packet in packets if isinstance(packet, bytes)], [b'\x01\x00', b'\x02\x00'])
        self.assertEqual(json.loads(packets[-1])['state'], 'stop')

    async def test_single_sentence_announces_length_before_pcm(self):
        self.session.synthesize_reply_pcm = AsyncMock(return_value=bytes(480))
        self.assertTrue(await self.session.handle_tts_sentence('测试'))
        header, audio = [call.args[0] for call in self.ws.send.await_args_list]
        self.assertEqual(json.loads(header)['pcm_bytes'], len(audio))

    async def test_single_sentence_falls_back_to_text_on_synthesis_error(self):
        self.session.synthesize_reply_pcm = AsyncMock(side_effect=ValueError('failure'))
        self.assertFalse(await self.session.handle_tts_sentence('测试'))
        self.ws.send.assert_awaited_once()
        header = json.loads(self.ws.send.await_args.args[0])
        self.assertEqual((header['text'], header['pcm_bytes']), ('测试', 0))

    async def test_pcm_pacing_carries_lead_across_short_sentence_frames(self):
        now = 0.0
        frames = []

        async def advance(seconds):
            nonlocal now
            now += seconds

        async def send(frame):
            frames.append((now, len(frame)))

        self.session.send_binary = send
        loop = types.SimpleNamespace(time=lambda: now)
        with patch.object(gateway.asyncio, 'get_running_loop', return_value=loop), \
             patch.object(gateway.asyncio, 'sleep', advance):
            deadline = await self.session.send_pcm_frames(bytes(960 * 7 + 480))
            await self.session.send_pcm_frames(bytes(960), deadline)
        self.assertEqual(frames[:8], [(0.0, 960)] * 7 + [(0.0, 480)])
        self.assertAlmostEqual(frames[8][0], 0.015)
        self.assertEqual(frames[8][1], 960)

    async def test_failed_synthesis_reports_failure_and_releases_speech_lock(self):
        self.session.handle_tts_sentence = AsyncMock(return_value=False)
        with patch.object(gateway, 'GATEWAY_TOKEN', 't' * 32), \
             patch.object(gateway, 'ACTIVE_SESSIONS', {'s': self.session}), \
             patch.object(gateway.asyncio, 'sleep', AsyncMock()):
            response = await gateway.handle_say(Request({'text': '测试'}))
        self.assertEqual(response.status, 502)
        self.assertFalse(self.session.speech_lock.locked())
        self.assertEqual(json.loads(self.ws.send.call_args.args[0])['state'], 'stop')

    async def test_synthesis_does_not_swallow_cancellation(self):
        started = asyncio.Event()
        class TTS:
            async def stream(self):
                started.set()
                await asyncio.Event().wait()
                yield {}
        with patch.object(gateway.PERSONA_MANAGER, 'get_tts_params', return_value=('zh-CN-XiaoxiaoNeural', '+0%', '+0Hz')), \
             patch.object(gateway.edge_tts, 'Communicate', return_value=TTS()):
            task = asyncio.create_task(self.session.synthesize_and_stream('测试'))
            await started.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError): await task

    def test_device_and_schedule_unknown_values_stay_invalid(self):
        for data in [{'action': 'open_app', 'app': 42}, {'action': 'mouse_move', 'dx': True},
                     {'action': 'mouse_drag', 'duration_ms': 999999}, {'action': 'key_press'}]:
            with self.assertRaises(ValueError): gateway.validate_device_payload(data)
        self.assertIn('无法读取', self.session.filter_tasks_by_date(None, '今天', datetime.datetime(2026,12,5)))
        self.assertEqual(gateway.beijing_now().utcoffset(), datetime.timedelta(hours=8))

    async def test_multidevice_notification_failure_keeps_locks_until_all_jobs_finish(self):
        started = asyncio.Event()
        finish = asyncio.Event()
        second = gateway.ClientSession(self.ws)
        async def speak(*args, **kwargs):
            started.set()
            await finish.wait()
            return True
        self.session.handle_tts_sentence = AsyncMock(side_effect=ConnectionError('offline'))
        second.handle_tts_sentence = speak
        self.session.send_json = AsyncMock(side_effect=ConnectionError('offline'))
        second.send_json = AsyncMock()
        job = asyncio.create_task(gateway.play_external_speech([self.session, second], '测试'))
        await started.wait()
        self.assertTrue(second.speech_lock.locked())
        self.assertFalse(job.done())
        finish.set()
        with patch.object(gateway.asyncio, 'sleep', AsyncMock()):
            self.assertFalse(await job)
        self.assertFalse(second.speech_lock.locked())
        second.send_json.assert_awaited_once()

    def test_model_titles_cannot_be_truncated_inside_utf8_characters(self):
        with self.assertRaises(ValueError):
            gateway.validate_tool_call('add_schedule', json.dumps({'title':'今天 ' + '查房'*30}))

    async def test_dc_offset_silence_is_rejected_without_calling_asr(self):
        import struct
        # Constant DC bias of 1050 (mimicking unfiltered INMP441 silence) must NOT trigger ASR
        dc_pcm = struct.pack('<8000h', *([1050] * 8000))
        self.session.send_json = AsyncMock()
        mock_asr = AsyncMock(return_value='幻觉文字')
        with patch.object(gateway, 'transcribe_audio', mock_asr):
            await self.session.handle_wake_check(dc_pcm)
            await self.session.process_user_audio(dc_pcm)
        mock_asr.assert_not_awaited()
        sent = [c.args[0] for c in self.session.send_json.await_args_list]
        self.assertEqual(sent[0], {'type': 'wake_check', 'wake': False, 'text': ''})
        self.assertEqual(sent[1]['type'], 'tts')
        self.assertEqual(sent[1]['state'], 'stop')

    async def test_tts_total_failure_still_delivers_llm_text_to_device(self):
        class FakeResp:
            status = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            @property
            def content(self):
                async def gen():
                    yield b'data: {"choices":[{"delta":{"content":"\xe4\xbd\xa0\xe5\xa5\xbd\xe5\x91\x80\xe3\x80\x82"}}]}\n'
                    yield b'data: [DONE]\n'
                return gen()
        class FakeHttp:
            def post(self, *a, **kw): return FakeResp()
        self.session.send_json = AsyncMock()
        with patch.object(gateway, 'get_provider_session', AsyncMock(return_value=FakeHttp())), \
             patch.object(gateway, 'synthesize_pcm', AsyncMock(side_effect=RuntimeError('tts down'))), \
             patch.object(gateway, 'RUNTIME_STORE', None), \
             patch.object(gateway.asyncio, 'sleep', AsyncMock()):
            await self.session.process_user_query('打个招呼')
        sent = [c.args[0] for c in self.session.send_json.await_args_list]
        sentence_starts = [m for m in sent if m.get('type') == 'tts' and m.get('state') == 'sentence_start']
        self.assertEqual(len(sentence_starts), 1)
        self.assertEqual(sentence_starts[0]['text'], '你好呀。')
        self.assertEqual(sent[-1]['state'], 'stop')
