import asyncio
import json
import pathlib
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import gateway
import wda_driver as wda
import vision_controller as vision


class PhoneExecutionTests(unittest.IsolatedAsyncioTestCase):
    def test_multistep_intent_and_ocr_commands(self):
        self.assertTrue(gateway.is_deep_phone_goal("打开微信看看最新消息"))
        self.assertTrue(gateway.is_deep_phone_goal("打开设置然后搜显示与亮度"))
        self.assertFalse(gateway.is_deep_phone_goal("打开微信"))
        for cmd in ("DO：tap_id [12]", "  DO: tap_id #12", "DO: tap_id 12"):
            self.assertEqual(vision.parse_agent_response(cmd)[1], [{"type": "tap_id", "id": 12}])
        self.assertEqual(vision.parse_agent_response("DO: tap_id [12] 13")[1], [])

    async def test_mirror_rechecks_stale_frame_without_replaying_tap(self):
        def frame(text):
            return vision.Capture(pathlib.Path('unused'), 1, 390, 844,
                                  [vision.TextItem(text, 1, 30, 30, 60, 20)])
        first, final = frame('设置'), frame('搜索')
        self.assertFalse(vision.verify_screen_changed(first, frame(''))[0])
        output = {}
        with patch.object(vision, 'run_native_action', AsyncMock(return_value={})) as native, \
             patch.object(vision, 'capture_phone_async', AsyncMock(side_effect=[first, final])), \
             patch.object(vision, 'draw_action_overlay', return_value=first.path), \
             patch.object(vision.asyncio, 'sleep', AsyncMock()):
            result = await vision.click_normalized_point(None, .4, .6, driver='mirror',
                                                          before_capture=first, capture_out=output)
        self.assertTrue(result['verified'])
        self.assertIs(output['after'], final)
        native.assert_awaited_once()

    async def test_mirror_open_search_and_verify_before_done(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'screen.png'
            path.write_bytes(b'mocked-frame')
            item = vision.TextItem('搜索', 1, 40, 100, 100, 40)
            frame = vision.Capture(path, 1, 390, 844, [item])
            plan = AsyncMock(side_effect=['DO: open 设置', 'DO: tap_id [1]\nDO: type 过早输入',
                                          'DO: replace_type 显示与亮度', 'DO: done 找到了显示与亮度'])
            with patch.object(vision, 'get_runtime_vlm_config', return_value={'chat_url':'fake','api_key':'test'}), \
                 patch.object(vision, 'resolve_active_driver', AsyncMock(return_value='mirror')), \
                 patch.object(vision, 'capture_phone_async', AsyncMock(return_value=frame)) as capture, \
                 patch.object(vision, 'build_vlm_screen_context', return_value=(path, {1: item}, '搜索')), \
                 patch.object(vision, '_call_vlm', plan), \
                 patch.object(vision, 'open_app', AsyncMock()) as launch, \
                 patch.object(vision, 'run_native_action', AsyncMock()) as native, \
                 patch.object(vision, 'click_normalized_point', AsyncMock(return_value={'verified': True})) as click, \
                 patch.object(vision.asyncio, 'sleep', AsyncMock()):
                result = await vision.run_multimodal_agent(None, '打开设置搜索显示与亮度')
                self.assertEqual(result['summary'], '找到了显示与亮度')
                self.assertEqual(capture.await_count, 4)
                launch.assert_awaited_once()
                click.assert_awaited_once()
                native.assert_awaited_once_with(vision.native_replace_type, '显示与亮度')
                plan.side_effect = ['DO: tap_id 1'] * 3
                click.reset_mock()
                with self.assertRaisesRegex(vision.VisionError, '停止重复'):
                    await vision.run_multimodal_agent(None, '点一下搜索')
                click.assert_awaited_once()

    def test_invalid_coordinates_do_not_turn_into_real_taps(self):
        for command in ['tap -50 200', 'tap 1001 100', 'swipe 0 0 500 2000', 'double_tap 1.5 20', 'tap 50 100 extra']:
            self.assertEqual(vision.parse_agent_response('DO: ' + command)[1], [], command)
        self.assertEqual(vision.parse_agent_response('DO: tap 0 1000')[1], [{'type': 'tap', 'x': 0, 'y': 1000}])

    def test_batches_require_fresh_observation_after_navigation_and_before_done(self):
        tap = {'type': 'tap_id', 'id': 1}
        typing = {'type': 'type', 'text': '你好'}
        self.assertEqual(vision.select_action_batch([tap, typing]), [tap, typing])
        self.assertEqual(vision.select_action_batch([tap, {'type': 'done'}]), [tap])
        self.assertEqual(vision.select_action_batch([tap, tap]), [tap])
        self.assertEqual(vision.select_action_batch([tap, typing, {'type': 'key', 'combo': 'enter'}]), [tap])

    def test_confirmation_is_not_inferred_from_a_new_instruction(self):
        for query in ['确认发送给李四', '发送的内容是什么', '继续搜索咖啡', '不要继续发送', '先不发']:
            self.assertFalse(gateway.is_confirmation_utterance(query), query)
        for query in ['确认发送', '好的发吧', '可以确认继续']:
            self.assertTrue(gateway.is_confirmation_utterance(query), query)

    def test_swipe_routing_does_not_drop_negation_or_other_steps(self):
        for goal in ['不要刷下一个', '下一条然后点赞', '下一个并收藏', '帮我搜索下一个视频']:
            self.assertEqual(vision.is_pure_swipe_goal(goal), '')
        self.assertEqual(vision.is_pure_swipe_goal('请帮我刷下一条'), 'next')

    async def test_confirmation_requires_valid_unexpired_token_bound_to_goal(self):
        pending = {'valid': {'goal': '发给张三', 'created_at': time.time()}}
        with patch.object(vision.MODEL_CONFIG, 'key', 'test'), patch.dict(vision.PENDING_AGENT_SESSIONS, pending, clear=True):
            for goal, token in [('发给张三', ''), ('发给张三', 'unknown'), ('发给李四', 'valid')]:
                with self.assertRaises(vision.VisionError):
                    await vision.run_multimodal_agent(None, goal, confirmed=True, confirm_token=token)
            self.assertIn('valid', vision.PENDING_AGENT_SESSIONS)
            vision.PENDING_AGENT_SESSIONS['valid']['created_at'] = 0
            with self.assertRaises(vision.VisionError):
                await vision.run_multimodal_agent(None, '发给张三', confirmed=True, confirm_token='valid')

    async def test_final_send_button_requires_confirmation_even_if_model_omits_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'screen.png'
            path.write_bytes(b'image-for-mocked-model')
            item = vision.TextItem('发送', .99, 100, 200, 80, 40)
            capture = vision.Capture(path, 1, 390, 844, [item])
            click = AsyncMock()
            with patch.object(vision.MODEL_CONFIG, 'key', 'test'), \
                 patch.object(vision, 'resolve_active_driver', AsyncMock(return_value='mirror')), \
                 patch.object(vision, 'capture_phone_async', AsyncMock(return_value=capture)), \
                 patch.object(vision, 'dismiss_system_popups', AsyncMock(return_value=capture)), \
                 patch.object(vision, 'build_vlm_screen_context', return_value=(path, {1: item}, '发送')), \
                 patch.object(vision, '_call_vlm', AsyncMock(return_value='DO: tap_id 1')), \
                 patch.object(vision, 'click_normalized_point', click), \
                 patch.dict(vision.PENDING_AGENT_SESSIONS, {}, clear=True):
                result = await vision.run_multimodal_agent(None, '给张三发送明天见', max_steps=1)
                self.assertEqual(result['status'], 'needs_confirmation')
                self.assertIn('张三', result['question'])
                self.assertIn(result['confirm_token'], vision.PENDING_AGENT_SESSIONS)
                click.assert_not_awaited()
                self.assertTrue(vision.sensitive_action_reason({'type': 'tap', 'x': 360, 'y': 260}, capture, {}, '发送消息'))

    async def test_http_rejects_wrong_types_and_cancels_timed_out_operation(self):
        class Request:
            headers = {}
            def __init__(self, body): self.body = body
            async def json(self): return self.body

        cancelled = asyncio.Event()
        async def slow(*args, **kwargs):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(vision, 'is_authorized', return_value=True), \
             patch.object(vision, 'operation_lock', asyncio.Lock()):
            for body in [[], None, {'goal': 42}, {'goal': '搜索', 'confirmed': 'false'}, {'goal': '搜索', 'confirm_token': False}]:
                response = await vision.handle_control(Request(body))
                self.assertEqual(response.status, 400)
            with patch.object(vision, 'CONTROL_TIMEOUT_SEC', .01), patch.object(vision, 'execute_goal', slow):
                response = await vision.handle_control(Request({'goal': '搜索咖啡'}))
                self.assertEqual(response.status, 504)
                self.assertEqual(json.loads(response.body)['code'], 'operation_timeout')
                self.assertTrue(cancelled.is_set())
                self.assertFalse(vision.operation_lock.locked())

    async def test_wda_does_not_retry_tap_or_type_after_ambiguous_failure(self):
        client = wda.WDAClient()
        request = AsyncMock(side_effect=wda.WDAError('无法连接 WDA: timeout'))
        with patch.object(client, 'window_size', AsyncMock(return_value=(390, 844))), \
             patch.object(client, '_session_request', request):
            with self.assertRaises(wda.WDAError):
                await client.tap_norm(None, .5, .5)
            self.assertEqual(request.await_count, 1)
        request = AsyncMock(side_effect=[
            {'value': {'ELEMENT': 'input'}}, {}, wda.WDAError('无法连接 WDA: timeout')])
        with patch.object(client, '_session_request', request):
            with self.assertRaises(wda.WDAError):
                await client.type_text(None, '明天见', replace_existing=True)
            self.assertEqual(request.await_count, 3)
        with self.assertRaises(wda.WDAError):
            await client.press_key(None, 'unsupported-key')

    async def test_cancelled_native_action_keeps_lock_until_worker_finishes(self):
        import threading
        started = threading.Event()
        finished = threading.Event()
        later_action = AsyncMock()
        lock = asyncio.Lock()

        def native_action():
            started.set()
            finished.wait(timeout=1)

        async def run():
            async with lock:
                await vision.run_native_action(native_action)
                await later_action()

        task = asyncio.create_task(run())
        while not started.is_set():
            await asyncio.sleep(.001)
        task.cancel()
        await asyncio.sleep(.01)
        self.assertFalse(task.done())
        self.assertTrue(lock.locked())
        finished.set()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(lock.locked())
        later_action.assert_not_awaited()

    async def test_unchanged_screen_does_not_retry_mirror_click(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'screen.png'
            path.write_bytes(b'test')
            capture = vision.Capture(path, 1, 390, 844, [])
            native = AsyncMock(return_value={'status': 'ok'})
            with patch.object(vision, 'run_native_action', native), \
                 patch.object(vision, 'capture_phone_async', AsyncMock(return_value=capture)), \
                 patch.object(vision, 'verify_screen_changed', return_value=(False, 0)), \
                 patch.object(vision, 'draw_action_overlay', return_value=path), \
                 patch.object(vision.asyncio, 'sleep', AsyncMock()):
                result = await vision.click_normalized_point(None, .5, .5, driver='mirror', before_capture=capture)
            self.assertFalse(result['verified'])
            self.assertEqual(native.await_count, 1)

    def test_confirmation_context_changes_with_draft_but_not_status_clock(self):
        def capture(message, clock):
            return vision.Capture(pathlib.Path('/tmp/mock.png'), 1, 390, 844, [
                vision.TextItem(clock, 1, 20, 20, 60, 20),
                vision.TextItem(message, 1, 100, 650, 120, 40),
            ])
        original = vision.confirmation_context(capture('转账100元', '10:20'))
        self.assertEqual(original, vision.confirmation_context(capture('转账100元', '10:21')))
        self.assertNotEqual(original, vision.confirmation_context(capture('转账1000元', '10:20')))

    async def test_changed_confirmation_screen_requires_new_confirmation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / 'screen.png'
            path.write_bytes(b'test')
            send = vision.TextItem('发送', 1, 300, 700, 80, 40)
            old = vision.Capture(path, 1, 390, 844, [send, vision.TextItem('张三', 1, 130, 50, 100, 30)])
            new = vision.Capture(path, 1, 390, 844, [send, vision.TextItem('李四', 1, 130, 50, 100, 30)])
            goal = '给张三发送明天见'
            pending = {'token': {'goal': goal, 'created_at': time.time(), 'context': vision.confirmation_context(old),
                                 'driver': 'mirror', 'reason': '发送消息'}}
            click = AsyncMock()
            with patch.object(vision.MODEL_CONFIG, 'key', 'test'), \
                 patch.object(vision, 'resolve_active_driver', AsyncMock(return_value='mirror')), \
                 patch.object(vision, 'capture_phone_async', AsyncMock(return_value=new)), \
                 patch.object(vision, 'dismiss_system_popups', AsyncMock(return_value=new)), \
                 patch.object(vision, 'build_vlm_screen_context', return_value=(path, {1: send}, '发送')), \
                 patch.object(vision, '_call_vlm', AsyncMock(return_value='DO: tap_id 1')), \
                 patch.object(vision, 'click_normalized_point', click), \
                 patch.dict(vision.PENDING_AGENT_SESSIONS, pending, clear=True):
                result = await vision.run_multimodal_agent(None, goal, True, max_steps=1, confirm_token='token')
                self.assertEqual(result['status'], 'needs_confirmation')
                click.assert_not_awaited()
                self.assertNotIn('token', vision.PENDING_AGENT_SESSIONS)

    async def test_manual_click_rejects_empty_nonfinite_and_out_of_range_inputs(self):
        class Request:
            headers = {}
            def __init__(self, data): self.data = data
            async def json(self): return self.data
        click = AsyncMock()
        with patch.object(vision, 'is_authorized', return_value=True), \
             patch.object(vision, 'operation_lock', asyncio.Lock()), \
             patch.object(vision, 'click_normalized_point', click):
            for data in [None, [], {}, {'x': True, 'y': .5}, {'x': .5, 'y': float('nan')}, {'x': -1, 'y': 0}]:
                response = await vision.handle_click_api(Request(data))
                self.assertEqual(response.status, 400)
            click.assert_not_awaited()

    async def test_driver_configuration_and_status_do_not_interleave_with_operation(self):
        class Request:
            headers = {}
            async def json(self): raise AssertionError('busy requests must not change configuration')
        lock = asyncio.Lock()
        with patch.object(vision, 'is_authorized', return_value=True), patch.object(vision, 'operation_lock', lock):
            async with lock:
                for handler in [vision.handle_wda_config, vision.handle_set_mode, vision.handle_status, vision.handle_wda_status]:
                    self.assertEqual((await handler(Request())).status, 409)

    async def test_wda_replace_never_appends_without_a_successfully_cleared_field(self):
        client = wda.WDAClient()
        for side_effect in [[{'value': {}}], [wda.WDAError('no such element')],
                            [{'value': {'ELEMENT': 'field'}}, wda.WDAError('unsupported operation')]]:
            request = AsyncMock(side_effect=side_effect)
            with patch.object(client, '_session_request', request):
                with self.assertRaises(wda.WDAError):
                    await client.type_text(None, '新内容', replace_existing=True)
            self.assertFalse(any(call.args[2] == '/wda/keys' for call in request.await_args_list))

    async def test_ble_ascii_text_is_chunked_and_waits_for_ack_with_new_deadline(self):
        payloads = []
        deadlines = []
        class Response:
            status = 200
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def text(self): return json.dumps({'status': 'ok', 'connected': True})
        class Session:
            def post(self, url, **kwargs):
                payloads.append(kwargs['json'])
                deadlines.append(kwargs['timeout'])
                return Response()
        text = 'x' * 150
        with patch.object(vision, 'DEVICE_TOKEN', 'test'):
            result = await vision.device_action(Session(), {'action': 'type_text', 'text': text})
            self.assertEqual(result['status'], 'ok')
            self.assertEqual(''.join(item['text'] for item in payloads), text)
            self.assertEqual([len(item['text']) for item in payloads], [64, 64, 22])
            self.assertTrue(all(deadline.total == 15 and deadline.sock_read == 14 for deadline in deadlines))
            for invalid in ['中文', 'a\nb', '']:
                with self.assertRaises(vision.VisionError):
                    await vision.device_action(Session(), {'action': 'type_text', 'text': invalid})
            self.assertEqual(len(payloads), 3)

    async def test_wda_rejects_invalid_or_error_payloads_even_with_http_200(self):
        class Response:
            status = 200
            def __init__(self, body): self.body = body
            async def __aenter__(self): return self
            async def __aexit__(self, *args): return False
            async def text(self): return self.body
        class Session:
            def __init__(self, body): self.body = body
            def request(self, *args, **kwargs): return Response(self.body)
        client = wda.WDAClient()
        for body in ['<html>upstream error</html>', '[]', '{"value":{"error":"invalid session id"}}', '{"status":13,"value":"error"}']:
            with self.assertRaises(wda.WDAError):
                await client._request(Session(body), 'POST', '/test')
        self.assertEqual(await client._request(Session('{"value":null}'), 'POST', '/test'), {'value': None})

    def test_phone_transcript_logging_honors_privacy_setting(self):
        with patch.object(vision, 'LOG_TRANSCRIPTS', False):
            self.assertNotIn('张三', vision.private_text('给张三发消息'))
            self.assertNotIn('明天见', vision.private_text([{'type': 'type', 'text': '明天见'}]))
        with patch.object(vision, 'LOG_TRANSCRIPTS', True):
            self.assertEqual(vision.private_text('明天见'), '明天见')
