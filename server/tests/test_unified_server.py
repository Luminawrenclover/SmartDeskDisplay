"""End-to-end tests for the refactored unified single-port SmartDesk Server (v0.5.0)."""
from __future__ import annotations

import asyncio
import json
import pathlib
import socket
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiohttp.test_utils import AioHTTPTestCase, TestClient, TestServer

SERVER_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import app as unified_app
import gateway
from core.storage import ConfigStore
from providers.registry import (
    resolve_effective_asr,
    resolve_effective_llm,
    resolve_effective_tts,
    resolve_effective_vlm,
)
from services.discovery import DiscoveryService
from services.ota_service import is_newer_version


class ConfigStoreAndProvidersTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = ConfigStore(db_path=pathlib.Path(self.tmp.name) / "test.db", auto_migrate_env=False)

    def test_zero_env_fresh_store_starts_uninitialized_and_masks_secrets(self):
        self.assertFalse(self.store.is_initialized())
        self.store.set_admin_password("secret123")
        self.assertTrue(self.store.is_initialized())
        self.assertTrue(self.store.verify_admin_password("secret123"))
        self.assertFalse(self.store.verify_admin_password("wrongpass"))

        self.store.update_settings({"llm": {"provider": "qwen", "api_key": "sk-1234567890abcdef", "model": "qwen-plus"}})
        pub = self.store.get_public_settings()
        self.assertEqual(pub["llm"]["api_key"], "")
        self.assertTrue(pub["llm"]["has_api_key"])
        self.assertEqual(pub["llm"]["api_key_masked"], "sk-1...cdef")

        # Updating model without sending a new api_key must preserve the stored secret
        self.store.update_settings({"llm": {"model": "qwen-turbo", "api_key": ""}})
        raw = self.store.get_all_settings()
        self.assertEqual(raw["llm"]["api_key"], "sk-1234567890abcdef")
        self.assertEqual(raw["llm"]["model"], "qwen-turbo")

    def test_multi_provider_resolution_supports_openai_compatible_and_ollama(self):
        self.store.update_settings(
            {
                "llm": {
                    "provider": "ollama",
                    "base_url": "http://127.0.0.1:11434/v1",
                    "api_key": "",
                    "model": "qwen2.5:7b",
                },
                "vlm": {"use_llm_credentials": True, "model": "qwen2.5vl:7b"},
                "asr": {
                    "provider": "siliconflow",
                    "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
                    "api_key": "sf-key-999",
                    "model": "FunAudioLLM/SenseVoiceSmall",
                },
                "tts": {"provider": "edge_tts", "voice": "zh-CN-YunxiNeural"},
            }
        )
        all_cfg = self.store.get_all_settings()
        llm = resolve_effective_llm(all_cfg)
        vlm = resolve_effective_vlm(all_cfg)
        asr = resolve_effective_asr(all_cfg)
        tts = resolve_effective_tts(all_cfg)

        self.assertEqual(llm["chat_url"], "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(vlm["chat_url"], "http://127.0.0.1:11434/v1/chat/completions")
        self.assertEqual(vlm["model"], "qwen2.5vl:7b")
        self.assertEqual(asr["api_key"], "sf-key-999")
        self.assertEqual(tts["provider"], "edge_tts")

    def test_custom_persona_and_schedule_crud(self):
        cp = self.store.upsert_custom_persona(
            {"name": "海盗船长", "prompt": "你是一位豪爽的海盗船长", "summary": "航海冒险风格"}
        )
        self.assertEqual(cp["name"], "海盗船长")
        self.assertEqual(len(self.store.list_custom_personas()), 1)
        self.assertTrue(self.store.delete_custom_persona(cp["id"]))
        self.assertEqual(len(self.store.list_custom_personas()), 0)

        item = self.store.add_schedule("12/08 白班")
        self.assertFalse(item["done"])
        toggled = self.store.toggle_schedule(item["id"])
        self.assertTrue(toggled["done"])
        self.assertTrue(self.store.delete_schedule(item["id"]))

    def test_semver_comparison(self):
        self.assertTrue(is_newer_version("0.5.1", "0.5.0"))
        self.assertTrue(is_newer_version("1.0.0", "0.9.9"))
        self.assertFalse(is_newer_version("0.5.0", "0.5.0"))
        self.assertFalse(is_newer_version("0.4.9", "0.5.0"))


class FirmwareTargetTests(unittest.IsolatedAsyncioTestCase):
    async def test_firmware_push_checks_release_and_exact_board_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            store = ConfigStore(db_path=pathlib.Path(directory) / "ota.db", auto_migrate_env=False)
            self.addCleanup(gateway.set_runtime_store, gateway.RUNTIME_STORE)
            server = unified_app.SmartDeskServer(store=store, enable_discovery=False)
            release = store.register_firmware("0.5.1", "board-a", "a.bin", "hash-a", 2048)
            self.assertIsNone(store.get_latest_firmware("board-b"))
            same_board = SimpleNamespace(device_id="online-a", board="board-a", send_json=AsyncMock())
            other_board = SimpleNamespace(device_id="online-b", board="board-b", send_json=AsyncMock())
            disconnecting = SimpleNamespace(
                device_id="disconnecting-a", board="board-a", send_json=AsyncMock(side_effect=ConnectionError),
            )

            async def push(**fields):
                body = {"board": "board-a", "expected_release_id": release["id"], "device_ids": ["online-a"], **fields}
                return await server.handle_firmware_push(SimpleNamespace(json=AsyncMock(return_value=body)))

            with patch.object(server, "_require_console_auth", return_value=None), \
                 patch.object(server, "_server_base_url", return_value="http://smartdesk.local"), \
                 patch.object(gateway, "get_active_sessions", return_value=[same_board, other_board, disconnecting]):
                self.assertEqual((await push(board="board-b")).status, 404)
                self.assertEqual((await push(expected_release_id=release["id"] + 1)).status, 409)
                self.assertEqual((await push(device_ids=["online-a", "online-b"])).status, 409)
                self.assertEqual((await push(device_ids=["offline-a"])).status, 409)
                same_board.send_json.assert_not_awaited()

                response = await push()
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.text)["pushed_to"], 1)
                same_board.send_json.assert_awaited_once()
                self.assertEqual(same_board.send_json.call_args.args[0]["version"], "0.5.1")
                other_board.send_json.assert_not_awaited()

                partial = await push(device_ids=["online-a", "disconnecting-a"])
                self.assertEqual(partial.status, 200)
                result = json.loads(partial.text)
                self.assertEqual(result["pushed_device_ids"], ["online-a"])
                self.assertEqual(result["failed_device_ids"], ["disconnecting-a"])


class UnifiedServerIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_store = gateway.RUNTIME_STORE
        self.orig_sessions = gateway.ACTIVE_SESSIONS
        self.orig_conns = gateway.ACTIVE_CONNECTIONS
        gateway.ACTIVE_SESSIONS = {}
        gateway.ACTIVE_CONNECTIONS = 0

        self.store = ConfigStore(db_path=pathlib.Path(self.tmp.name) / "srv.db", auto_migrate_env=False)
        self.srv = unified_app.SmartDeskServer(store=self.store, port=18080, enable_discovery=False)
        self.app = self.srv.create_web_app()
        self.server = TestServer(self.app)
        self.client = TestClient(self.server)
        await self.client.start_server()

    async def asyncTearDown(self):
        await self.client.close()
        gateway.set_runtime_store(self.orig_store)
        gateway.ACTIVE_SESSIONS = self.orig_sessions
        gateway.ACTIVE_CONNECTIONS = self.orig_conns
        self.tmp.cleanup()

    async def test_onboarding_activation_ws_sync_and_firmware_ota(self):
        # 1. Fresh server requires onboarding and blocks protected endpoints
        r = await self.client.get("/api/setup/status")
        self.assertEqual(r.status, 200)
        st = await r.json()
        self.assertFalse(st["initialized"])

        denied = await self.client.get("/api/settings")
        self.assertEqual(denied.status, 403)

        # 2. Complete onboarding wizard -> sets session cookie immediately
        r = await self.client.post(
            "/api/setup/complete",
            json={
                "password": "my-open-pass",
                "llm": {
                    "provider": "deepseek",
                    "base_url": "https://api.deepseek.com/v1",
                    "model": "deepseek-chat",
                    "api_key": "sk-test-key-123456",
                },
                "weather": {"city_name": "上海", "latitude": 31.2304, "longitude": 121.4737},
            },
        )
        self.assertEqual(r.status, 200)

        # 3. Authenticated console can read masked settings & add schedules
        r = await self.client.get("/api/settings")
        self.assertEqual(r.status, 200)
        cfg = (await r.json())["settings"]
        self.assertEqual(cfg["weather"]["city_name"], "上海")
        self.assertTrue(cfg["llm"]["has_api_key"])

        r = await self.client.post("/api/schedules", json={"text": "12/10 架构评审"})
        self.assertEqual(r.status, 200)

        # 4. Xiaozhi-style /api/ota bootstrap -> 6-digit activation code
        r = await self.client.post(
            "/api/ota",
            headers={"Device-Id": "AA:BB:CC:DD:EE:FF", "Client-Id": "cid-1234", "Firmware-Version": "0.5.0"},
            json={"board_type": "esp32-s3-devkitc-1"},
        )
        self.assertEqual(r.status, 200)
        ota1 = await r.json()
        self.assertEqual(ota1["status"], "pending_activation")
        code = ota1["activation"]["code"]
        challenge = ota1["activation"]["challenge"]
        self.assertEqual(len(code), 6)
        self.assertTrue(code.isdigit())

        # 5. User enters 6-digit code in Web Console to bind device
        r = await self.client.post("/api/devices/activate", json={"code": code, "name": "书桌智能屏"})
        self.assertEqual(r.status, 200)
        act_res = await r.json()
        self.assertEqual(act_res["device"]["name"], "书桌智能屏")

        # 6. Wrong challenge does NOT steal the one-time device token
        r_bad = await self.client.post(
            "/api/ota",
            headers={"Device-Id": "AA:BB:CC:DD:EE:FF"},
            json={"challenge": "wrong-challenge"},
        )
        self.assertEqual((await r_bad.json())["status"], "pending_activation")

        # 7. Device polls /api/ota with valid challenge -> gets one-time device_token + ws_url
        r = await self.client.post(
            "/api/ota",
            headers={"Device-Id": "AA:BB:CC:DD:EE:FF", "Firmware-Version": "0.5.0"},
            json={"challenge": challenge},
        )
        ota2 = await r.json()
        self.assertEqual(ota2["status"], "activated")
        device_token = ota2["device_token"]
        self.assertTrue(device_token.startswith("sd_"))
        self.assertEqual(ota2["config"]["city_name"], "上海")

        # 8. Device connects to single-port WebSocket /ws/v1/ with its issued token
        async with self.client.ws_connect(
            "/ws/v1/",
            headers={"Authorization": f"Bearer {device_token}", "Device-Id": "AA:BB:CC:DD:EE:FF"},
        ) as ws:
            await ws.send_json({"type": "hello", "version": 1, "firmware": "0.5.0"})
            received = {}
            for _ in range(3):
                msg = await ws.receive_json(timeout=2)
                received[msg["type"]] = msg
            self.assertIn("hello", received)
            self.assertIn("config_sync", received)
            self.assertEqual(received["config_sync"]["city_name"], "上海")
            self.assertIn("sync_schedules", received)
            self.assertEqual(len(received["sync_schedules"]["items"]), 1)
            self.assertEqual(received["sync_schedules"]["items"][0]["text"], "12/10 架构评审")

            # Send device telemetry -> visible in /api/devices
            await ws.send_json({"type": "device_status", "wifi_rssi": -52, "battery_percent": 95})
            await asyncio.sleep(0.05)
            dev_list = (await (await self.client.get("/api/devices")).json())["devices"]
            self.assertEqual(len(dev_list), 1)
            self.assertTrue(dev_list[0]["online"])
            self.assertEqual(dev_list[0]["telemetry"]["wifi_rssi"], -52)

        # 9. Browser-side TTS preview works even with no hardware online
        with patch.object(unified_app, "synthesize_browser_audio", AsyncMock(return_value=(b"ID3mockmp3", "audio/mpeg"))):
            r = await self.client.post("/api/tts/preview_audio", json={"voice": "zh-CN-XiaoxiaoNeural", "text": "你好"})
            self.assertEqual(r.status, 200)
            self.assertEqual(r.content_type, "audio/mpeg")
            self.assertEqual(await r.read(), b"ID3mockmp3")

        # 10. Firmware upload validates ESP32 magic byte 0xE9 and serves binary
        from aiohttp import FormData

        bad_fd = FormData()
        bad_fd.add_field("version", "0.5.1")
        bad_fd.add_field("file", b"NOT_ESP32" * 600, filename="bad.bin")
        r_bad_fw = await self.client.post("/api/firmware/upload", data=bad_fd)
        self.assertEqual(r_bad_fw.status, 400)

        good_bin = b"\xe9" + (b"\x00" * 5000)
        good_fd = FormData()
        good_fd.add_field("version", "0.5.1")
        good_fd.add_field("board", "esp32-s3-devkitc-1")
        good_fd.add_field("file", good_bin, filename="firmware.bin")
        r_good_fw = await self.client.post("/api/firmware/upload", data=good_fd)
        self.assertEqual(r_good_fw.status, 200)
        rel = (await r_good_fw.json())["release"]
        dl = await self.client.get(f"/api/firmware/download/{rel['filename']}")
        self.assertEqual(dl.status, 200)
        self.assertEqual(await dl.read(), good_bin)

        # 11. Subsequent /api/ota with bound device token advertises the newer 0.5.1 firmware
        r_ota3 = await self.client.post(
            "/api/ota",
            headers={
                "Device-Id": "AA:BB:CC:DD:EE:FF",
                "Firmware-Version": "0.5.0",
                "Authorization": f"Bearer {device_token}",
            },
            json={"board_type": "esp32-s3-devkitc-1"},
        )
        ota3 = await r_ota3.json()
        self.assertEqual(ota3["status"], "bound")
        self.assertEqual(ota3["firmware"]["version"], "0.5.1")
        self.assertIn("/api/firmware/download/", ota3["firmware"]["url"])

        # 12. Unbinding revokes device token immediately
        r_del = await self.client.delete("/api/devices/AA:BB:CC:DD:EE:FF")
        self.assertEqual(r_del.status, 200)
        self.assertIsNone(self.store.verify_device_token(device_token))


class UdpDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_udp_discovery_responds_with_server_metadata(self):
        # Bind an ephemeral high UDP port so tests never collide with a running server
        test_port = 28123
        disc = DiscoveryService(http_port=8000, version="0.5.0", udp_port=test_port)
        # Only start UDP responder part by patching builtin mdns/zeroconf out
        with patch.object(disc, "_try_start_zeroconf", return_value=True):
            await disc.start()
        try:
            def probe_udp():
                sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                sock.settimeout(1.5)
                try:
                    sock.sendto(b"SMARTDESK_DISCOVER_V1", ("127.0.0.1", test_port))
                    data, _ = sock.recvfrom(1024)
                    return data
                finally:
                    sock.close()

            data = await asyncio.get_running_loop().run_in_executor(None, probe_udp)
            parsed = json.loads(data.decode("utf-8"))
            self.assertEqual(parsed["service"], "smartdesk")
            self.assertEqual(parsed["port"], 8000)
            self.assertTrue(parsed["ota_url"].endswith("/api/ota"))
            self.assertTrue(parsed["ws_url"].endswith("/ws/v1/"))
        finally:
            await disc.stop()


class WeatherCitySearchTests(unittest.IsolatedAsyncioTestCase):
    async def test_major_city_filters_homonymous_hamlets_and_non_settlements(self):
        from services.weather import WeatherService

        ws = WeatherService()
        # 1) 内置精选城市（如「杭州」「海口」）直接精确命中，不再出现同名小村落
        hz = await ws.search_cities("杭州")
        self.assertEqual(len(hz), 1)
        self.assertEqual(hz[0]["name"], "杭州")
        self.assertEqual(hz[0]["admin"], "浙江省")

        hk = await ws.search_cities("海口")
        self.assertEqual(len(hk), 1)
        self.assertEqual(hk[0]["admin"], "海南省")

        # 2) 非内置城市搜索时，自动剔除无人口小村落(PPL)及山峰/岛屿(MT/ISL)
        mock_remote = [
            {"name": "景德镇", "admin1": "江西", "admin2": "景德镇市", "country": "中国", "feature_code": "PPLA2", "population": 1618000, "latitude": 29.2926, "longitude": 117.2079},
            {"name": "景德镇", "admin1": "四川", "admin2": "甘孜", "country": "中国", "feature_code": "PPL", "population": None, "latitude": 30.065, "longitude": 102.195},
            {"name": "景德镇山", "admin1": "浙江", "admin2": None, "country": "中国", "feature_code": "MT", "population": None, "latitude": 30.4, "longitude": 122.3},
        ]
        with patch.object(ws, "_query_open_meteo", AsyncMock(side_effect=[mock_remote, []])):
            jdz = await ws.search_cities("景德镇")
        self.assertEqual(len(jdz), 1)
        self.assertEqual(jdz[0]["name"], "景德镇")
        self.assertEqual(jdz[0]["admin"], "江西")


class ScheduleParserTests(unittest.IsolatedAsyncioTestCase):
    def test_extract_schedule_payload_handles_prose_think_and_structured_dicts(self):
        from services.schedule_parser import extract_schedule_payload

        # 1) Prose + fenced JSON (exact failure pattern when model explains before JSON)
        raw_prose = (
            "<think>先核对行列</think>\n"
            "通过识别图片中的排班表，王五的班次如下：\n"
            "```json\n"
            '{"table_title": "12月排班表", "summary": "共2条", "items": [{"date": "12/07", "shift": "白班"}, {"text": "12/08 夜班 20:00-08:00"}]}\n'
            "```\n祝工作顺利。"
        )
        parsed = extract_schedule_payload(raw_prose)
        self.assertIsNotNone(parsed)
        self.assertEqual(parsed["table_title"], "12月排班表")
        self.assertEqual(len(parsed["items"]), 2)
        self.assertEqual(parsed["items"][0]["text"], "12/07 白班")
        self.assertEqual(parsed["items"][1]["text"], "12/08 夜班 20:00-08:00")

        # 2) Bare JSON array wrapped in prose
        parsed_arr = extract_schedule_payload('结果如下：[{"text": "12/09 休"}]')
        self.assertIsNotNone(parsed_arr)
        self.assertEqual(parsed_arr["items"], [{"text": "12/09 休"}])

    async def test_two_stage_vlm_to_llm_and_text_parse(self):
        from services import schedule_parser

        settings = {
            "llm": {
                "provider": "deepseek",
                "base_url": "https://api.deepseek.com/v1",
                "api_key": "sk-test",
                "model": "deepseek-chat",
                "disable_thinking": True,
            },
            "vlm": {
                "enabled": True,
                "use_llm_credentials": True,
                "model": "deepseek-flash",
            },
            "assistant": {"ocr_custom_prompt": ""},
        }

        # Two-stage mode: VLM transcribes markdown table -> primary LLM emits clean JSON
        stage1_md = "| 姓名 | 12/07 | 12/08 |\n|---|---|---|\n| 王五 | 白班 | 夜班 |"
        stage2_json = '{"table_title": "心内科排班", "summary": "王五共2条", "items": [{"text": "12/07 白班"}, {"text": "12/08 夜班"}]}'
        with patch.object(
            schedule_parser,
            "_call_chat_model",
            AsyncMock(side_effect=[(200, stage1_md, ""), (200, stage2_json, "")]),
        ) as mocked_call:
            res = await schedule_parser.parse_schedule_with_llm(
                None,
                settings,
                image_url="data:image/png;base64,AAAA",
                name_filter="王五",
                template_id="hospital",
                deep_refine=True,
            )
            self.assertEqual(mocked_call.await_count, 2)
            self.assertTrue(res["stage2_used"])
            self.assertEqual(res["model_used"], "deepseek-flash → deepseek-chat")
            self.assertEqual(len(res["items"]), 2)
            self.assertEqual(res["items"][0]["text"], "12/07 白班")

        # Pure text paste mode -> calls primary LLM directly
        with patch.object(
            schedule_parser,
            "_call_chat_model",
            AsyncMock(return_value=(200, '{"summary": "文本解析2条", "items": [{"text": "12/10 早班"}]}', "")),
        ) as mocked_text:
            res_txt = await schedule_parser.parse_schedule_with_llm(
                None,
                settings,
                raw_text="12月10日 王五 早班",
                name_filter="王五",
            )
            self.assertEqual(mocked_text.await_count, 1)
            self.assertEqual(res_txt["model_used"], "deepseek-chat")
            self.assertEqual(res_txt["items"], [{"text": "12/10 早班"}])

    def test_grid_detector_and_xlsx_extractor(self):
        import io
        import zipfile
        from PIL import Image, ImageDraw
        from services.grid_roster import analyze_cell_ink, detect_table_grid, extract_spreadsheet_text

        # 1) Synthetic 10x10 gridded roster image
        im = Image.new("RGB", (500, 300), "white")
        d = ImageDraw.Draw(im)
        for r in range(11):
            y = 30 + r * 24
            d.line([(20, y), (480, y)], fill=(30, 30, 30), width=1)
        for c in range(11):
            x = 20 + c * 46
            d.line([(x, 30), (x, 270)], fill=(30, 30, 30), width=1)
        # Draw red text-like mark inside cell (row 2, col 3) and leave (row 2, col 4) blank
        d.rectangle([20 + 3 * 46 + 10, 30 + 2 * 24 + 6, 20 + 3 * 46 + 26, 30 + 2 * 24 + 18], fill=(220, 20, 20))

        ys, xs = detect_table_grid(im)
        self.assertGreaterEqual(len(ys), 10)
        self.assertGreaterEqual(len(xs), 10)
        has_red, col_red = analyze_cell_ink(im, xs[3], ys[2], xs[4], ys[3])
        has_blank, _ = analyze_cell_ink(im, xs[4], ys[2], xs[5], ys[3])
        self.assertTrue(has_red)
        self.assertEqual(col_red, "红字")
        self.assertFalse(has_blank)

        # 2) Zero-dependency .xlsx extraction
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?><sst><si><t>姓名</t></si><si><t>12/01</t></si><si><t>王小明</t></si><si><t>白班</t></si></sst>',
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?><worksheet><sheetData>'
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                "</sheetData></worksheet>",
            )
        tsv = extract_spreadsheet_text("roster.xlsx", buf.getvalue())
        self.assertIn("姓名\t12/01", tsv)
        self.assertIn("王小明\t白班", tsv)


class PetThemeSwitchingTests(unittest.IsolatedAsyncioTestCase):
    async def test_pet_theme_persistence_validation_and_live_push(self):
        orig_store = gateway.RUNTIME_STORE
        orig_sessions = gateway.ACTIVE_SESSIONS
        orig_conns = gateway.ACTIVE_CONNECTIONS
        gateway.ACTIVE_SESSIONS = {}
        gateway.ACTIVE_CONNECTIONS = 0
        try:
            with tempfile.TemporaryDirectory() as tmp:
                store = ConfigStore(db_path=pathlib.Path(tmp) / "theme.db", auto_migrate_env=False)
                srv = unified_app.SmartDeskServer(store=store, port=18081, enable_discovery=False)
                app = srv.create_web_app()
                async with TestClient(TestServer(app)) as client:
                    # Complete onboarding wizard -> authenticated console cookie
                    r = await client.post("/api/setup/complete", json={"password": "testpassword123"})
                    self.assertEqual(r.status, 200)

                    # Bootstrap & activate a device
                    ota = await client.post(
                        "/api/ota",
                        headers={"Device-Id": "AA:BB:CC:DD:EE:01", "Client-Id": "cid-1", "Firmware-Version": "0.6.0"},
                        json={"application": {"version": "0.6.0"}, "board": {"type": "esp32-s3-devkitc-1"}},
                    )
                    self.assertEqual(ota.status, 200)
                    act_code = (await ota.json())["activation"]["code"]
                    act = await client.post("/api/devices/activate", json={"code": act_code, "name": "测试屏"})
                    self.assertEqual(act.status, 200)
                    dev = (await act.json())["device"]
                    self.assertEqual(dev["config"]["pet_theme"], "capylulu")
                    self.assertFalse(dev["config"]["night_auto_theme"])

                    # Attach mock active session to verify live WS push
                    sent: list[dict] = []

                    class DummySession:
                        device_id = "AA:BB:CC:DD:EE:01"
                        session_id = "sess-1"
                        device_telemetry: dict = {}

                        async def send_json(self, payload):
                            sent.append(payload)

                    dummy = DummySession()
                    with patch.object(srv, "_find_sessions_for_device", return_value=[dummy]):
                        # Invalid theme rejected
                        bad = await client.patch(
                            "/api/devices/AA:BB:CC:DD:EE:01",
                            json={"pet_theme": "invalid_pet"},
                        )
                        self.assertEqual(bad.status, 400)

                        # Valid theme + night_auto_theme persisted and pushed live
                        ok = await client.patch(
                            "/api/devices/AA:BB:CC:DD:EE:01",
                            json={"pet_theme": "astro_dark", "night_auto_theme": True},
                        )
                        self.assertEqual(ok.status, 200)
                        body = await ok.json()
                        self.assertEqual(body["device"]["config"]["pet_theme"], "astro_dark")
                        self.assertTrue(body["device"]["config"]["night_auto_theme"])
                        self.assertEqual(
                            sent[-1],
                            {
                                "type": "iot",
                                "command": "set_theme",
                                "pet_theme": "astro_dark",
                                "night_auto_theme": True,
                            },
                        )

                        # Also verify command endpoint set_theme (including new capylulu_dark studio skin)
                        cmd = await client.post(
                            "/api/devices/AA:BB:CC:DD:EE:01/command",
                            json={"command": "set_theme", "pet_theme": "capylulu_dark"},
                        )
                        self.assertEqual(cmd.status, 200)
                        self.assertEqual(sent[-1]["pet_theme"], "capylulu_dark")

                    # Verify _push_sync_to_session emits persisted pet_theme
                    sent.clear()
                    await srv._push_sync_to_session(dummy)
                    sync_msgs = [m for m in sent if m.get("type") == "config_sync"]
                    self.assertEqual(len(sync_msgs), 1)
                    self.assertEqual(sync_msgs[0]["pet_theme"], "capylulu_dark")
                    self.assertTrue(sync_msgs[0]["night_auto_theme"])
        finally:
            gateway.set_runtime_store(orig_store)
            gateway.ACTIVE_SESSIONS = orig_sessions
            gateway.ACTIVE_CONNECTIONS = orig_conns

