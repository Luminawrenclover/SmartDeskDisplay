import pathlib
import re
import sys
import unittest

SERVER_DIR = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SERVER_DIR))

import vision_controller as vision


class VisionControllerTests(unittest.TestCase):
    def test_extracts_search_query_and_app(self):
        goal = "打开高德，帮我搜索香格里拉"
        self.assertEqual(vision.detect_app(goal), "高德")
        self.assertEqual(vision.extract_search_query(goal), "香格里拉")

    def test_extracts_wechat_reply(self):
        name, content = vision.extract_reply_parts("打开微信，给林小雨回消息，说明天见")
        self.assertEqual(name, "林小雨")
        self.assertEqual(content, "明天见")
        name2, content2 = vision.extract_reply_parts("打开微信给张三发消息明天见")
        self.assertEqual(name2, "张三")
        self.assertEqual(content2, "明天见")
        name3, content3 = vision.extract_reply_parts("微信发给李四说晚上一起吃饭")
        self.assertEqual(name3, "李四")
        self.assertEqual(content3, "晚上一起吃饭")

    def test_text_similarity_is_conservative(self):
        self.assertGreater(vision.similarity("林小雨", "林小雨"), 0.95)
        self.assertLess(vision.similarity("香格里拉", "腾讯新闻"), 0.5)

    def test_sensitive_message_requires_confirmation(self):
        async def run():
            return await vision.run_reply(None, "林小雨", "转账 100 元", False)
        import asyncio
        result = asyncio.run(run())
        self.assertEqual(result["status"], "needs_confirmation")

    def test_parse_agent_response_handsy_format(self):
        sample = """THINK: 上一次点击已经成功打开了设置页面。Wi-Fi 图标在屏幕上方，我将点击它。
DO: tap 200 350
DO: type "home_wifi"
DO: key enter
DO: swipe 500 800 500 300
DO: confirm 支付金额 20 元
DO: done 设置成功"""
        think, actions = vision.parse_agent_response(sample)
        self.assertIn("设置页面", think)
        self.assertEqual(len(actions), 6)
        self.assertEqual(actions[0], {"type": "tap", "x": 200, "y": 350})
        self.assertEqual(actions[1], {"type": "type", "text": "home_wifi"})
        self.assertEqual(actions[2], {"type": "key", "combo": "enter"})
        self.assertEqual(actions[3], {"type": "swipe", "x1": 500, "y1": 800, "x2": 500, "y2": 300})
        self.assertEqual(actions[4], {"type": "confirm", "reason": "支付金额 20 元"})
        self.assertEqual(actions[5], {"type": "done", "answer": "设置成功"})

    def test_localhost_write_endpoints_require_bearer_token(self):
        import asyncio

        class FakeRequest:
            remote = "127.0.0.1"
            headers = {}

        async def run():
            r1 = await vision.handle_click_api(FakeRequest())
            r2 = await vision.handle_action_api(FakeRequest())
            r3 = await vision.handle_transcribe_audio(FakeRequest())
            return r1.status, r2.status, r3.status

        self.assertEqual(asyncio.run(run()), (401, 401, 401))

    def test_parse_agent_response_with_tap_id_and_think_tags(self):
        sample = """<think>内部推理过程</think>
THINK: 看到联系人列表里的张三，直接用编号点击并输入中文消息。
DO: tap_id 7
DO: replace_type 明天早上九点开会
DO: double_tap 320 480"""
        think, actions = vision.parse_agent_response(sample)
        self.assertIn("张三", think)
        self.assertEqual(actions[0], {"type": "tap_id", "id": 7})
        self.assertEqual(actions[1], {"type": "replace_type", "text": "明天早上九点开会"})
        self.assertEqual(actions[2], {"type": "double_tap", "x": 320, "y": 480})

    def test_pure_swipe_goal_does_not_hijack_complex_goals(self):
        self.assertEqual(vision.is_pure_swipe_goal("下一个视频"), "next")
        self.assertEqual(vision.is_pure_swipe_goal("刷上一条"), "previous")
        self.assertEqual(vision.is_pure_swipe_goal("打开抖音搜索猫咪看下一个视频"), "")
        self.assertEqual(vision.is_pure_swipe_goal("打开微信给张三发消息说明天见"), "")
        self.assertEqual(vision.is_pure_swipe_goal("帮我点一份美团外卖瑞幸生椰拿铁"), "")

    def test_build_vlm_screen_context_generates_som_ids(self):
        import tempfile
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmp:
            img_path = pathlib.Path(tmp) / "screen.png"
            Image.new("RGB", (390, 844), color=(20, 20, 20)).save(img_path)
            cap = vision.Capture(
                path=img_path,
                window_id=1,
                width=390,
                height=844,
                items=[
                    vision.TextItem("微信", 0.98, 20, 780, 60, 30),
                    vision.TextItem("搜索", 0.95, 160, 100, 70, 30),
                ],
            )
            out_path, id_map, text_list = vision.build_vlm_screen_context(cap)
            self.assertTrue(out_path.is_file())
            self.assertEqual(len(id_map), 2)
            self.assertEqual(id_map[1].text, "微信")
            self.assertIn('[2] "搜索"', text_list)

    def test_execute_goal_routes_wechat_and_waimai_to_multimodal_agent(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        async def run():
            mock_agent = AsyncMock(return_value={"status": "ok", "summary": "mocked"})
            with patch.object(vision, "run_multimodal_agent", mock_agent):
                await vision.execute_goal("打开微信给张三发消息说明天见", False, confirm_token="abc")
                await vision.execute_goal("帮我点一份美团外卖黄焖鸡", False)
            return mock_agent.call_args_list

        calls = asyncio.run(run())
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0].args[1], "打开微信给张三发消息说明天见")
        self.assertEqual(calls[0].kwargs.get("confirm_token"), "abc")
        self.assertEqual(calls[1].args[1], "帮我点一份美团外卖黄焖鸡")

    def test_calibrated_scales_math_and_clamping(self):
        sx, sy = vision.compute_calibrated_scales(200, 400, 0.5, 0.5)
        self.assertAlmostEqual(sx, (200 / 0.5) / 393.0, places=3)
        self.assertAlmostEqual(sy, (400 / 0.5) / 852.0, places=3)
        sx_hi, sy_hi = vision.compute_calibrated_scales(2000, 4000, 0.05, 0.05)
        self.assertEqual(sx_hi, 4.0)
        self.assertEqual(sy_hi, 4.0)

    def test_control_mode_switching_ble_shortcut_never_uses_mirror(self):
        orig_mode = vision.CONTROL_MODE
        try:
            vision.CONTROL_MODE = "ble_shortcut"
            self.assertFalse(vision.should_use_mirror(allow_auto_open=True))
            vision.CONTROL_MODE = "mirror"
            self.assertTrue(vision.should_use_mirror(allow_auto_open=False))
        finally:
            vision.CONTROL_MODE = orig_mode

    def test_bridge_sync_uploads_image_and_delivers_chinese_clipboard(self):
        import asyncio
        import io
        import json
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (120, 260), color=(30, 40, 50)).save(buf, format="PNG")
        png_bytes = buf.getvalue()

        orig_token = vision.DEVICE_TOKEN
        orig_clip = vision.BRIDGE_STATE.pending_clipboard
        orig_ev = vision.BRIDGE_STATE.upload_event
        orig_clip_ev = vision.BRIDGE_STATE.clipboard_delivered_event

        class FakeUploadRequest:
            headers = {"Authorization": "Bearer " + "x" * 32, "Content-Type": "image/png"}

            async def read(self):
                return png_bytes

        async def run():
            vision.DEVICE_TOKEN = "x" * 32
            vision.BRIDGE_STATE.pending_clipboard = "明天早上九点开会"
            vision.BRIDGE_STATE.upload_event = asyncio.Event()
            vision.BRIDGE_STATE.clipboard_delivered_event = asyncio.Event()
            resp = await vision.handle_bridge_sync(FakeUploadRequest())
            return resp.status, json.loads(resp.body.decode("utf-8")), vision.BRIDGE_STATE.upload_event.is_set(), vision.BRIDGE_STATE.clipboard_delivered_event.is_set()

        try:
            status, payload, up_set, clip_set = asyncio.run(run())
            self.assertEqual(status, 200)
            self.assertEqual(payload["status"], "ok")
            self.assertEqual(payload["clipboard"], "明天早上九点开会")
            self.assertEqual((payload["width"], payload["height"]), (120, 260))
            self.assertTrue(up_set)
            self.assertTrue(clip_set)
            self.assertEqual(vision.BRIDGE_STATE.pending_clipboard, "")
        finally:
            vision.DEVICE_TOKEN = orig_token
            vision.BRIDGE_STATE.pending_clipboard = orig_clip
            vision.BRIDGE_STATE.upload_event = orig_ev
            vision.BRIDGE_STATE.clipboard_delivered_event = orig_clip_ev

    def test_crop_screen_content_trims_black_bars_and_titlebar(self):
        import tempfile
        from PIL import Image, ImageDraw

        # 构造 440x540 画布：左右各 100px 纯黑边，顶部 40px 均匀灰色标题栏，中间 240x500 深色 iOS 内容区
        img = Image.new("RGB", (440, 540), color=(0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.rectangle([100, 0, 339, 39], fill=(48, 48, 48))  # QuickTime/窗口顶部均匀灰色标题栏
        draw.rectangle([100, 40, 339, 539], fill=(12, 12, 14))  # 深色模式 iPhone 屏幕底色
        # 顶部状态栏时间与信号亮色区域（跨多个 step_x 采样点，保留状态栏不被裁掉）
        draw.rectangle([120, 40, 175, 58], fill=(245, 245, 245))
        draw.rectangle([130, 220, 300, 340], fill=(90, 170, 250))
        # 底部 iOS 深色 TabBar/Dock 与 Home Indicator
        draw.rectangle([100, 490, 339, 539], fill=(34, 34, 38))
        draw.rectangle([180, 526, 260, 531], fill=(210, 210, 210))

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tmp_path = pathlib.Path(tf.name)
        try:
            img.save(tmp_path, format="PNG")
            vision.crop_screen_content(tmp_path)
            with Image.open(tmp_path) as cropped:
                self.assertEqual(cropped.size, (240, 500))
        finally:
            tmp_path.unlink(missing_ok=True)

    def test_split_chinese_chunks(self):
        self.assertEqual(
            vision._split_chinese_chunks("瑞幸生椰拿铁abc"),
            ["瑞幸生", "椰拿铁", "abc"],
        )
        self.assertEqual(vision._split_chinese_chunks(""), [])

    def test_resolve_active_driver_screen_ble_and_auto(self):
        import asyncio
        from unittest.mock import AsyncMock, patch

        orig_mode = vision.CONTROL_MODE
        try:
            vision.CONTROL_MODE = "screen_ble"
            self.assertFalse(vision.should_use_mirror(allow_auto_open=True))
            self.assertEqual(asyncio.run(vision.resolve_active_driver(None)), "screen_ble")

            vision.CONTROL_MODE = "auto"
            with patch.object(vision.WDA, "is_available", AsyncMock(return_value=False)), \
                 patch.object(vision, "find_screen_stream_window", return_value={"id": 123, "owner": "QuickTime Player"}):
                self.assertEqual(asyncio.run(vision.resolve_active_driver(None)), "screen_ble")
        finally:
            vision.CONTROL_MODE = orig_mode

    def test_sqlite_store_shares_token_vlm_and_plugin_health(self):
        import asyncio
        import json
        import os
        import tempfile
        from unittest.mock import patch
        from aiohttp.test_utils import TestClient, TestServer
        from app import SmartDeskServer
        from core.storage import ConfigStore
        import gateway

        with tempfile.TemporaryDirectory() as tmp:
            db_path = pathlib.Path(tmp) / "smartdesk.db"
            store = ConfigStore(db_path=db_path, auto_migrate_env=False)
            store.set_admin_password("secret123")
            store.update_settings({
                "llm": {
                    "provider": "qwen",
                    "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
                    "api_key": "sk-qwen-live-test",
                    "model": "qwen-plus",
                },
                "vlm": {
                    "use_llm_credentials": True,
                    "model": "qwen-vl-plus",
                },
            })

            orig_token = vision.DEVICE_TOKEN
            orig_store = vision._RUNTIME_STORE
            orig_store_path = vision._RUNTIME_STORE_PATH
            orig_gw_store = gateway.RUNTIME_STORE
            try:
                vision.DEVICE_TOKEN = ""
                vision._RUNTIME_STORE = None
                vision._RUNTIME_STORE_PATH = None

                async def run():
                    # Start vision controller test server reading isolated SQLite DB
                    with patch.dict(os.environ, {"SMARTDESK_DATA_DIR": tmp}):
                        v_app = vision.create_app()
                        async with TestClient(TestServer(v_app)) as v_client:
                            v_url = str(v_client.make_url("")).rstrip("/")
                            srv = SmartDeskServer(store=store, enable_discovery=False)
                            s_app = srv.create_web_app()
                            async with TestClient(TestServer(s_app)) as s_client:
                                login = await s_client.post("/api/auth/login", json={"password": "secret123"})
                                self.assertEqual(login.status, 200)
                                # Enabling plugin should auto-generate shared legacy token
                                upd = await s_client.post(
                                    "/api/settings",
                                    json={"plugins": {"iphone_vision_enabled": True, "vision_url": v_url}},
                                )
                                self.assertEqual(upd.status, 200)
                                shared_token = store.get_legacy_gateway_token()
                                self.assertGreaterEqual(len(shared_token), 16)
                                self.assertEqual(gateway.get_runtime_gateway_token(), shared_token)

                                # Vision controller accepts shared SQLite token & hot-reloads Qwen VLM
                                vlm = vision.get_runtime_vlm_config()
                                self.assertEqual(vlm["provider"], "qwen")
                                self.assertEqual(vlm["model"], "qwen-vl-plus")
                                self.assertEqual(vlm["api_key"], "sk-qwen-live-test")

                                health = await v_client.get("/healthz")
                                self.assertEqual(health.status, 200)
                                hdata = await health.json()
                                self.assertEqual(hdata["vlm_model"], "qwen-vl-plus")

                                # Auth check: missing token fails 401, shared token passes
                                bad = await v_client.get("/api/iphone/bridge/clipboard")
                                self.assertEqual(bad.status, 401)
                                ok = await v_client.get(
                                    "/api/iphone/bridge/clipboard",
                                    headers={"Authorization": f"Bearer {shared_token}"},
                                )
                                self.assertEqual(ok.status, 200)

                                # Unified Server /api/plugins/status detects vision online via /healthz
                                with patch("app.platform.system", return_value="Darwin"):
                                    pst = await s_client.get("/api/plugins/status")
                                    self.assertEqual(pst.status, 200)
                                    pdata = await pst.json()
                                    self.assertTrue(pdata["iphone_vision"]["online"])

                asyncio.run(run())
            finally:
                vision.DEVICE_TOKEN = orig_token
                vision._RUNTIME_STORE = orig_store
                vision._RUNTIME_STORE_PATH = orig_store_path
                gateway.set_runtime_store(orig_gw_store)

        # Verify docs/flash/manifest.json matches src/config.h FIRMWARE_VERSION and parts exist on disk
        config_h = (SERVER_DIR.parent / "src" / "config.h").read_text(encoding="utf-8")
        fw_match = re.search(r'#define\s+FIRMWARE_VERSION\s+"([^"]+)"', config_h)
        self.assertIsNotNone(fw_match, "FIRMWARE_VERSION missing in src/config.h")
        expected_version = fw_match.group(1)

        flash_dir = SERVER_DIR.parent / "docs" / "flash"
        manifest = json.loads((flash_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["version"], expected_version)
        parts = manifest["builds"][0]["parts"]
        self.assertEqual([p["offset"] for p in parts], [0, 32768, 57344, 65536])
        for p in parts:
            bin_path = flash_dir / p["path"]
            self.assertTrue(bin_path.is_file() and bin_path.stat().st_size > 0, f"missing {bin_path}")


if __name__ == "__main__":
    unittest.main()
