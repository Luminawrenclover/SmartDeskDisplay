import datetime
import asyncio
import json
import pathlib
import sys
import tempfile
import unittest

SERVER_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))

import gateway
import persona_manager


class GatewayLogicTests(unittest.TestCase):
    def test_rejects_noise_and_accepts_speech(self):
        self.assertTrue(gateway.is_hallucination_or_noise(""))
        self.assertTrue(gateway.is_hallucination_or_noise("[Music]"))
        self.assertTrue(gateway.is_hallucination_or_noise("aaaaaa"))
        self.assertFalse(gateway.is_hallucination_or_noise("明天上午查房"))

    def test_relative_schedule_dates(self):
        now = datetime.datetime(2026, 11, 4, 9, 30)  # 星期三
        self.assertEqual(gateway.normalize_schedule_title("明天 查房", now), "11/05 查房")
        self.assertEqual(gateway.normalize_schedule_title("今天 白班", now), "11/04 白班")
        self.assertEqual(gateway.normalize_schedule_title("下周周一 夜班", now), "11/09 夜班")
        self.assertEqual(gateway.normalize_schedule_title("下周一 夜班", now), "11/09 夜班")
        self.assertEqual(gateway.normalize_schedule_title("下周五 白班", now), "11/13 白班")
        self.assertEqual(gateway.normalize_schedule_title("11/08 白班", now), "11/08 白班")
        self.assertEqual(gateway.normalize_schedule_title("每天白天健身", now), "每天 白天健身")
        self.assertEqual(gateway.normalize_schedule_title("每日 晨跑", now), "每天 晨跑")

    def test_schedule_filter(self):
        tasks = [
            {"text": "11/04 白班", "done": False},
            {"text": "11/05 夜班", "done": False},
            {"text": "每天 白天健身", "done": False},
            {"text": "11/06 休息", "done": True},
        ]
        now = datetime.datetime(2026, 11, 4, 9, 30)
        tomorrow = gateway.ClientSession.filter_tasks_by_date(None, tasks, "明天", now)
        self.assertIn("11/05 夜班", tomorrow)
        self.assertIn("每天 白天健身", tomorrow)
        self.assertNotIn("11/04 白班", tomorrow)

    def test_bearer_token_comparison(self):
        original = gateway.GATEWAY_TOKEN
        try:
            gateway.GATEWAY_TOKEN = "a" * 32
            self.assertTrue(gateway.token_is_valid("a" * 32))
            self.assertFalse(gateway.token_is_valid("b" * 32))
            self.assertEqual(
                gateway.get_bearer_token({"Authorization": "Bearer " + "a" * 32}),
                "a" * 32,
            )
        finally:
            gateway.GATEWAY_TOKEN = original

    def test_tool_definitions_disambiguation(self):
        tools_by_name = {t["function"]["name"]: t["function"] for t in gateway.TOOLS_DEF}
        self.assertIn("set_volume", tools_by_name)
        self.assertIn("control_iphone", tools_by_name)
        self.assertIn("严禁用于手机音量", tools_by_name["set_volume"]["description"])
        iphone_actions = tools_by_name["control_iphone"]["parameters"]["properties"]["action"]["enum"]
        self.assertIn("home", iphone_actions)
        self.assertIn("lock_screen", iphone_actions)
        self.assertIn("vol_up", iphone_actions)
        self.assertIn("next_video", iphone_actions)

    def test_deep_phone_intent_and_confirmation_routing(self):
        self.assertTrue(gateway.has_action_intent_for_query("帮我点个外卖"))
        self.assertTrue(gateway.has_action_intent_for_query("点杯奶茶"))
        self.assertTrue(gateway.has_action_intent_for_query("确认"))
        self.assertTrue(gateway.has_action_intent_for_query("发吧"))
        self.assertTrue(gateway.has_action_intent_for_query("随便说什么", has_pending_vision=True))
        self.assertFalse(gateway.has_action_intent_for_query("讲个笑话吧"))

        self.assertTrue(gateway.is_deep_phone_goal("打开微信给张三发消息说明天见"))
        self.assertTrue(gateway.is_deep_phone_goal("打开美团点一份烧烤外卖"))
        self.assertTrue(gateway.is_deep_phone_goal("打开美团帮我点黄焖鸡"))
        self.assertTrue(gateway.is_deep_phone_goal("帮我在美团定一份猪脚饭"))
        self.assertTrue(gateway.is_deep_phone_goal("打开美团点一碗面"))
        self.assertTrue(gateway.is_deep_phone_goal("打开美团点奶茶"))
        self.assertTrue(gateway.is_deep_phone_goal("给妈妈回个消息说晚上回家"))
        self.assertFalse(gateway.is_deep_phone_goal("打开微信"))
        self.assertFalse(gateway.is_deep_phone_goal("打开美团"))

        self.assertTrue(gateway.is_confirmation_utterance("确认"))
        self.assertTrue(gateway.is_confirmation_utterance("确定发送"))
        self.assertTrue(gateway.is_confirmation_utterance("好的发吧"))
        self.assertFalse(gateway.is_confirmation_utterance("不要发了"))
        self.assertTrue(gateway.is_cancellation_utterance("算了不发了"))
        self.assertTrue(gateway.is_cancellation_utterance("取消"))

    def test_pending_vision_session_state(self):
        session = object.__new__(gateway.ClientSession)
        session.pending_vision_goal = ""
        session.pending_vision_token = ""
        session.pending_vision_question = ""
        session.pending_vision_at = 0.0

        self.assertFalse(session.has_pending_vision())
        session.set_pending_vision("打开微信给张三发消息说明天见", "tok123", "确认发送吗？")
        self.assertTrue(session.has_pending_vision())
        self.assertEqual(session.pending_vision_token, "tok123")
        # 超过 180 秒自动过期清理
        self.assertFalse(session.has_pending_vision(now_ts=session.pending_vision_at + 200.0))
        self.assertEqual(session.pending_vision_goal, "")


class GatewayHTTPTests(unittest.IsolatedAsyncioTestCase):
    async def test_health_requires_token(self):
        class Request:
            headers = {}

        response = await gateway.handle_health(Request())
        self.assertEqual(response.status, 401)

    async def test_health_with_valid_token(self):
        original = gateway.GATEWAY_TOKEN
        try:
            gateway.GATEWAY_TOKEN = "c" * 32

            class Request:
                headers = {"Authorization": "Bearer " + "c" * 32}

            response = await gateway.handle_health(Request())
            self.assertEqual(response.status, 200)
            self.assertEqual(response.content_type, "application/json")
        finally:
            gateway.GATEWAY_TOKEN = original

    async def test_device_action_requires_token(self):
        class Request:
            headers = {}

        response = await gateway.handle_device_action(Request())
        self.assertEqual(response.status, 401)

    async def test_bridge_proxy_requires_token_and_rejects_traversal(self):
        original = gateway.GATEWAY_TOKEN
        try:
            gateway.GATEWAY_TOKEN = "f" * 32

            class UnauthReq:
                headers = {}
                match_info = {"tail": "sync"}

            r1 = await gateway.handle_bridge_proxy(UnauthReq())
            self.assertEqual(r1.status, 401)

            class BadPathReq:
                headers = {"Authorization": "Bearer " + "f" * 32}
                match_info = {"tail": "../healthz"}

            r2 = await gateway.handle_bridge_proxy(BadPathReq())
            self.assertEqual(r2.status, 400)
        finally:
            gateway.GATEWAY_TOKEN = original

    async def test_device_status_reports_offline_after_auth(self):
        original_token = gateway.GATEWAY_TOKEN
        original_sessions = gateway.ACTIVE_SESSIONS
        try:
            gateway.GATEWAY_TOKEN = "d" * 32
            gateway.ACTIVE_SESSIONS = set()

            class Request:
                headers = {"Authorization": "Bearer " + "d" * 32}

            response = await gateway.handle_device_status(Request())
            self.assertEqual(response.status, 503)
            self.assertIn(b"device_offline", response.body)
        finally:
            gateway.GATEWAY_TOKEN = original_token
            gateway.ACTIVE_SESSIONS = original_sessions


    async def test_say_resets_aborted_flag(self):
        original_token = gateway.GATEWAY_TOKEN
        original_sessions = gateway.ACTIVE_SESSIONS
        spoken = []

        class DummySession:
            session_id = "s1"
            is_aborted = True

            async def handle_tts_sentence(self, text):
                if not self.is_aborted:
                    spoken.append(text)

            async def send_json(self, data):
                pass

        try:
            gateway.GATEWAY_TOKEN = "e" * 32
            gateway.ACTIVE_SESSIONS = {"s1": DummySession()}

            class Request:
                headers = {"Authorization": "Bearer " + "e" * 32}

                async def json(self):
                    return {"text": "你好世界"}

            response = await gateway.handle_say(Request())
            self.assertEqual(response.status, 200)
            self.assertEqual(spoken, ["你好世界"])
        finally:
            gateway.GATEWAY_TOKEN = original_token
            gateway.ACTIVE_SESSIONS = original_sessions

    async def test_device_schedule_requires_token_and_forwards_commands(self):
        import json as _json

        class UnauthReq:
            headers = {}

        unauth = await gateway.handle_device_schedule(UnauthReq())
        self.assertEqual(unauth.status, 401)

        original_token = gateway.GATEWAY_TOKEN
        original_sessions = gateway.ACTIVE_SESSIONS
        sent = []

        class DummySession:
            session_id = "s1"

            async def send_json(self, data):
                sent.append(data)

        try:
            gateway.GATEWAY_TOKEN = "g" * 32
            gateway.ACTIVE_SESSIONS = {"s1": DummySession()}

            class Req:
                headers = {"Authorization": "Bearer " + "g" * 32}

                async def json(self):
                    return {"clear": True, "title": "每天白天健身", "switch_view": "calendar"}

            resp = await gateway.handle_device_schedule(Req())
            self.assertEqual(resp.status, 200)
            payload = _json.loads(resp.body.decode("utf-8"))
            self.assertEqual(payload["added_titles"], ["每天 白天健身"])
            self.assertEqual(
                sent,
                [
                    {"type": "iot", "command": "clear_schedule"},
                    {"type": "iot", "command": "add_schedule", "title": "每天 白天健身"},
                    {"type": "iot", "command": "switch_view", "view": "calendar"},
                ],
            )
        finally:
            gateway.GATEWAY_TOKEN = original_token
            gateway.ACTIVE_SESSIONS = original_sessions


class GatewayDeviceRequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_device_ack_matching_is_exact(self):
        session = object.__new__(gateway.ClientSession)
        session.device_requests = {}
        future = asyncio.get_running_loop().create_future()
        session.device_requests["request-a"] = future

        self.assertFalse(session.complete_device_request({"request_id": "other"}))
        self.assertTrue(session.complete_device_request({"request_id": "request-a", "status": "ok"}))
        self.assertEqual(await future, {"request_id": "request-a", "status": "ok"})


class PersonaManagerTests(unittest.IsolatedAsyncioTestCase):
    def test_persona_persistence_and_hint_resolution(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = pathlib.Path(tmp) / "persona_config.json"
            mgr = persona_manager.PersonaManager(config_path=cfg_path)
            self.assertEqual(mgr.get_config()["persona_id"], "warm")

            self.assertEqual(persona_manager.resolve_voice_from_hint("东北话"), "zh-CN-liaoning-XiaobeiNeural")
            self.assertEqual(persona_manager.resolve_voice_from_hint("播音男声"), "zh-CN-YunyangNeural")
            self.assertEqual(persona_manager.resolve_persona_from_hint("傲娇"), "tsundere")
            self.assertEqual(persona_manager.resolve_persona_from_hint("毒舌损友"), "sharp")

            updated, changed = mgr.update(
                {
                    "persona_id": "tsundere",
                    "user_title": "老板",
                    "custom_prompt": "喜欢在结尾轻轻哼一声",
                    "rate_pct": 99,
                    "pitch_hz": -50,
                },
                apply_preset_voice=True,
            )
            self.assertTrue(changed)
            self.assertEqual(updated["persona_id"], "tsundere")
            self.assertEqual(updated["voice"], "zh-CN-XiaoyiNeural")
            self.assertEqual(updated["rate"], "+40%")
            self.assertEqual(updated["pitch"], "-12Hz")

            prompt = mgr.build_system_prompt("2026年12月04日 星期五 17:30")
            self.assertIn("傲娇", prompt)
            self.assertIn("老板", prompt)
            self.assertIn("轻轻哼一声", prompt)

            # 重新加载验证持久化落盘
            reloaded = persona_manager.PersonaManager(config_path=cfg_path)
            rcfg = reloaded.get_config()
            self.assertEqual(rcfg["persona_id"], "tsundere")
            self.assertEqual(rcfg["voice"], "zh-CN-XiaoyiNeural")
            self.assertEqual(rcfg["user_title"], "老板")
            self.assertEqual(rcfg["custom_prompt"], "喜欢在结尾轻轻哼一声")

            # 无配置文件时应支持通过参数设置默认性格与音色
            fresh_path = pathlib.Path(tmp) / "fresh_persona.json"
            sharp_mgr = persona_manager.PersonaManager(
                config_path=fresh_path,
                default_voice="zh-CN-liaoning-XiaobeiNeural",
                default_persona="sharp",
            )
            scfg = sharp_mgr.get_config()
            self.assertEqual(scfg["persona_id"], "sharp")
            self.assertEqual(scfg["voice"], "zh-CN-liaoning-XiaobeiNeural")

    def test_voice_persona_intent_routing(self):
        self.assertTrue(gateway.has_action_intent_for_query("换个男声和我聊天"))
        self.assertTrue(gateway.has_action_intent_for_query("切换成毒舌性格"))
        self.assertTrue(gateway.has_action_intent_for_query("语速说慢一点"))
        self.assertFalse(gateway.has_action_intent_for_query("讲个笑话吧"))

    async def test_persona_http_endpoints_auth_update_and_preview(self):
        original_token = gateway.GATEWAY_TOKEN
        original_mgr = gateway.PERSONA_MANAGER
        original_sessions = gateway.ACTIVE_SESSIONS
        spoken = []

        class DummySession:
            session_id = "p1"
            is_aborted = True
            chat_history = [{"role": "user", "content": "old"}]

            async def handle_tts_sentence(self, text, tts_override=None):
                if not self.is_aborted:
                    spoken.append((text, tts_override))

            async def send_json(self, data):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            try:
                gateway.GATEWAY_TOKEN = "p" * 32
                gateway.PERSONA_MANAGER = persona_manager.PersonaManager(
                    config_path=pathlib.Path(tmp) / "persona_config.json"
                )
                sess = DummySession()
                gateway.ACTIVE_SESSIONS = {"p1": sess}

                class UnauthReq:
                    headers = {}

                self.assertEqual((await gateway.handle_persona_get(UnauthReq())).status, 401)
                self.assertEqual((await gateway.handle_persona_update(UnauthReq())).status, 401)

                class UpdateReq:
                    headers = {"Authorization": "Bearer " + "p" * 32}

                    async def json(self):
                        return {
                            "persona_id": "sharp",
                            "voice": "zh-CN-YunxiNeural",
                            "rate_pct": 14,
                            "pitch_hz": -2,
                            "user_title": "兄弟",
                        }

                resp = await gateway.handle_persona_update(UpdateReq())
                self.assertEqual(resp.status, 200)
                body = json.loads(resp.body.decode("utf-8"))
                self.assertEqual(body["config"]["persona_id"], "sharp")
                self.assertEqual(body["config"]["voice"], "zh-CN-YunxiNeural")
                self.assertEqual(sess.chat_history, [])

                class PreviewReq:
                    headers = {"Authorization": "Bearer " + "p" * 32}

                    async def json(self):
                        return {"voice": "zh-TW-HsiaoChenNeural", "rate_pct": 4, "text": "试听一下台湾腔"}

                presp = await gateway.handle_persona_preview(PreviewReq())
                self.assertEqual(presp.status, 200)
                self.assertEqual(len(spoken), 1)
                self.assertEqual(spoken[0][0], "试听一下台湾腔")
                self.assertEqual(spoken[0][1]["voice"], "zh-TW-HsiaoChenNeural")
            finally:
                gateway.GATEWAY_TOKEN = original_token
                gateway.PERSONA_MANAGER = original_mgr
                gateway.ACTIVE_SESSIONS = original_sessions


if __name__ == "__main__":
    unittest.main()
