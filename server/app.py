#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SmartDeskDisplay Unified Server (v0.7.6)
========================================
Single-port (default :8000) HTTP + WebSocket server inspired by Xiaozhi AI:
- Zero-.env startup with interactive Web Onboarding Wizard
- LAN auto-discovery (UDP broadcast + lightweight mDNS _smartdesk._tcp.local)
- Xiaozhi-style /api/ota bootstrap, 6-digit activation code binding, and HTTP OTA updates
- Hot-reloaded multi-provider LLM / VLM / ASR / TTS settings stored in SQLite
- Dual-mode voice preview (instant browser playback + real device speaker playback)
- Centralized weather push, schedule sync, custom personas, and optional macOS iPhone plugin
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import pathlib
import platform
import re
import secrets
import sys
import time
from typing import Any, Optional

import aiohttp
from aiohttp import web

SERVER_DIR = pathlib.Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import gateway
from core.auth import (
    SESSION_COOKIE_NAME,
    SESSION_TTL_SECONDS,
    extract_bearer_token,
    sign_session_cookie,
    verify_session_cookie,
)
from core.storage import ConfigStore, OCR_TEMPLATES, VALID_PET_THEMES
from persona_manager import PERSONA_BY_ID, VOICE_BY_ID, resolve_voice_from_hint
from providers.registry import (
    build_ssl_context,
    get_presets_payload,
    resolve_effective_asr,
    resolve_effective_llm,
    resolve_effective_tts,
    resolve_effective_vlm,
    test_llm_connection,
)
from providers.tts import synthesize_browser_audio
from services.discovery import DiscoveryService, detect_lan_ip
from services.grid_roster import extract_spreadsheet_text
from services.ota_service import OtaService
from services.schedule_parser import parse_schedule_with_llm
from services.weather import WeatherService

SERVER_VERSION = "0.7.6"
STATIC_DIR = SERVER_DIR / "static"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("SmartDeskServer")


class _AiohttpWsAdapter:
    """Adapt aiohttp WebSocketResponse to gateway.ClientSession's send/close interface."""

    def __init__(self, ws: web.WebSocketResponse, remote_ip: str):
        self._ws = ws
        self.remote_address = (remote_ip or "127.0.0.1", 0)
        self._send_lock = asyncio.Lock()

    async def send(self, data: str | bytes) -> None:
        async with self._send_lock:
            if self._ws.closed:
                raise ConnectionError("websocket closed")
            if isinstance(data, bytes):
                await self._ws.send_bytes(data)
            else:
                await self._ws.send_str(str(data))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        if not self._ws.closed:
            await self._ws.close(code=code, message=reason.encode("utf-8", errors="ignore"), drain=False)


class SmartDeskServer:
    def __init__(
        self,
        store: Optional[ConfigStore] = None,
        port: int = 8000,
        bind_host: str = "0.0.0.0",
        enable_discovery: bool = True,
    ):
        self.store = store or ConfigStore()
        self.port = port
        self.bind_host = bind_host
        self.enable_discovery = enable_discovery
        self.ota = OtaService(self.store)
        self.weather = WeatherService()
        self.discovery = DiscoveryService(http_port=port, version=SERVER_VERSION)
        self.started_at = time.time()
        self._weather_task: Optional[asyncio.Task] = None

        # Attach live SQLite store to gateway runtime engine
        gateway.set_runtime_store(self.store)
        # Sync persona manager voice/persona with stored TTS preference if available
        tts_sec = self.store.get_section("tts")
        if tts_sec.get("voice") and not (SERVER_DIR / "persona_config.json").is_file():
            try:
                gateway.PERSONA_MANAGER.update(
                    {
                        "voice": tts_sec.get("voice"),
                        "rate_pct": tts_sec.get("rate_pct", 0),
                        "pitch_hz": tts_sec.get("pitch_hz", 0),
                    }
                )
            except Exception:
                pass

    # ==================== Auth Helpers ====================

    def _is_console_authenticated(self, request: web.Request) -> bool:
        if not self.store.is_initialized():
            return False
        cookie = request.cookies.get(SESSION_COOKIE_NAME, "")
        if cookie and verify_session_cookie(self.store.get_session_secret(), cookie):
            return True
        bearer = extract_bearer_token(request.headers)
        if bearer and self.store.verify_device_token(bearer):
            return True
        return False

    def _require_console_auth(self, request: web.Request) -> Optional[web.Response]:
        if not self.store.is_initialized():
            return web.json_response(
                {"status": "error", "code": "setup_required", "msg": "请先完成首次初始化向导"},
                status=403,
            )
        if not self._is_console_authenticated(request):
            return web.json_response(
                {"status": "error", "code": "unauthorized", "msg": "请先登录控制台"},
                status=401,
            )
        return None

    def _server_base_url(self, request: web.Request) -> str:
        host = request.headers.get("X-Forwarded-Host") or request.headers.get("Host") or ""
        proto = request.headers.get("X-Forwarded-Proto") or request.scheme or "http"
        if not host or host.startswith(("127.0.0.1", "localhost", "0.0.0.0")):
            host = f"{detect_lan_ip()}:{self.port}"
        return f"{proto}://{host}"

    def _find_sessions_for_device(self, device_id: str) -> list[gateway.ClientSession]:
        sessions = gateway.get_active_sessions()
        if not device_id or device_id == "all":
            return sessions
        matched = [s for s in sessions if getattr(s, "device_id", "") == device_id]
        return matched

    async def _push_sync_to_session(self, session: gateway.ClientSession) -> None:
        """Push server-managed config, weather, and schedules to a connected ESP32."""
        settings = self.store.get_all_settings()
        dev = self.store.get_device(session.device_id) if session.device_id else None
        dev_cfg = dev.get("config", {}) if dev else {}
        weather_cfg = settings.get("weather", {})
        assistant_cfg = settings.get("assistant", {})

        try:
            await session.send_json(
                {
                    "type": "config_sync",
                    "city_name": weather_cfg.get("city_name", "北京"),
                    "volume": int(dev_cfg.get("volume", 60)),
                    "brightness": int(dev_cfg.get("brightness", 220)),
                    "auto_carousel": bool(dev_cfg.get("auto_carousel", True)),
                    "pet_theme": str(dev_cfg.get("pet_theme", "capylulu")),
                    "night_auto_theme": bool(dev_cfg.get("night_auto_theme", False)),
                    "wake_words": list(assistant_cfg.get("wake_words", ["噜噜", "小智"])),
                }
            )
            schedules = self.store.list_schedules()
            await session.send_json(
                {
                    "type": "sync_schedules",
                    "items": [{"text": s["text"], "done": bool(s["done"])} for s in schedules],
                }
            )
            cached_weather = self.weather.get_cached()
            if cached_weather:
                await session.send_json({"type": "weather", **cached_weather})
        except Exception as exc:
            logger.debug("[SYNC] 推送初始化数据失败: %s", exc)

    async def broadcast_schedules(self) -> None:
        schedules = self.store.list_schedules()
        payload = {
            "type": "sync_schedules",
            "items": [{"text": s["text"], "done": bool(s["done"])} for s in schedules],
        }
        for s in gateway.get_active_sessions():
            try:
                await s.send_json(payload)
            except Exception:
                pass

    async def broadcast_weather(self, force: bool = False) -> Optional[dict[str, Any]]:
        wcfg = self.store.get_section("weather")
        data = await self.weather.fetch(
            city_name=wcfg.get("city_name", "北京"),
            latitude=float(wcfg.get("latitude", 39.9042)),
            longitude=float(wcfg.get("longitude", 116.4074)),
            force=force,
        )
        if data:
            for s in gateway.get_active_sessions():
                try:
                    await s.send_json({"type": "weather", **data})
                except Exception:
                    pass
        return data

    async def broadcast_config_sync(self) -> None:
        for s in gateway.get_active_sessions():
            await self._push_sync_to_session(s)

    async def _weather_background_loop(self) -> None:
        try:
            await asyncio.sleep(2.0)
            while True:
                await self.broadcast_weather(force=False)
                mins = max(5, int(self.store.get_section("weather").get("refresh_minutes", 30) or 30))
                await asyncio.sleep(mins * 60)
        except asyncio.CancelledError:
            pass

    # ==================== Static UI ====================

    async def handle_index(self, request: web.Request) -> web.StreamResponse:
        index_file = STATIC_DIR / "index.html"
        if index_file.is_file():
            return web.FileResponse(index_file, headers={"Cache-Control": "no-store"})
        return web.Response(
            text="<h1>SmartDesk Server is running</h1><p>Console static files missing in server/static/index.html</p>",
            content_type="text/html",
            charset="utf-8",
        )

    # ==================== Onboarding & Auth ====================

    async def handle_setup_status(self, request: web.Request) -> web.Response:
        settings = self.store.get_all_settings()
        llm = resolve_effective_llm(settings)
        asr = resolve_effective_asr(settings)
        lan_ip = detect_lan_ip()
        return web.json_response(
            {
                "status": "ok",
                "version": SERVER_VERSION,
                "initialized": self.store.is_initialized(),
                "authenticated": self._is_console_authenticated(request),
                "has_llm_key": bool(llm["api_key"]) or llm["provider"] == "ollama",
                "has_asr_key": bool(asr["api_key"]) or asr["provider"] == "custom",
                "device_count": len(self.store.list_devices()),
                "online_devices": len(gateway.get_active_sessions()),
                "lan_ip": lan_ip,
                "server_url": f"http://{lan_ip}:{self.port}",
                "ws_url": f"ws://{lan_ip}:{self.port}/ws/v1/",
                "platform": platform.system(),
            }
        )

    async def handle_setup_complete(self, request: web.Request) -> web.Response:
        if self.store.is_initialized():
            return web.json_response({"status": "error", "msg": "系统已完成初始化，请直接登录"}, status=409)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "JSON 格式无效"}, status=400)

        password = str(body.get("password", "")).strip()
        try:
            self.store.set_admin_password(password)
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)

        settings_patch = {
            k: body[k] for k in ("llm", "vlm", "asr", "tts", "weather", "assistant", "plugins") if isinstance(body.get(k), dict)
        }
        if settings_patch:
            self.store.update_settings(settings_patch)
            if "tts" in settings_patch and settings_patch["tts"].get("voice"):
                try:
                    gateway.PERSONA_MANAGER.update({"voice": settings_patch["tts"]["voice"]})
                except Exception:
                    pass

        resp = web.json_response({"status": "ok", "msg": "初始化完成，欢迎使用 SmartDeskDisplay！"})
        token = sign_session_cookie(self.store.get_session_secret())
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            token,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="Lax",
            path="/",
        )
        return resp

    async def handle_auth_login(self, request: web.Request) -> web.Response:
        if not self.store.is_initialized():
            return web.json_response({"status": "error", "code": "setup_required", "msg": "请先完成首次初始化"}, status=403)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        password = str(body.get("password", ""))
        if not self.store.verify_admin_password(password):
            return web.json_response({"status": "error", "msg": "密码错误，请重试"}, status=401)
        resp = web.json_response({"status": "ok"})
        cookie = sign_session_cookie(self.store.get_session_secret())
        resp.set_cookie(
            SESSION_COOKIE_NAME,
            cookie,
            max_age=SESSION_TTL_SECONDS,
            httponly=True,
            samesite="Lax",
            path="/",
        )
        return resp

    async def handle_auth_logout(self, request: web.Request) -> web.Response:
        resp = web.json_response({"status": "ok"})
        resp.del_cookie(SESSION_COOKIE_NAME, path="/")
        return resp

    async def handle_change_password(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        old_pw = str(body.get("old_password", ""))
        new_pw = str(body.get("new_password", ""))
        if not self.store.verify_admin_password(old_pw):
            return web.json_response({"status": "error", "msg": "原密码不正确"}, status=400)
        try:
            self.store.set_admin_password(new_pw)
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        return web.json_response({"status": "ok", "msg": "控制台密码已更新"})

    # ==================== Xiaozhi-Style OTA Bootstrap & 6-Digit Activation ====================

    async def handle_ota(self, request: web.Request) -> web.Response:
        body: dict[str, Any] = {}
        try:
            if request.can_read_body:
                raw = await request.text()
                if raw.strip():
                    body = json.loads(raw)
        except Exception:
            body = {}

        device_id = (
            request.headers.get("Device-Id")
            or request.headers.get("device-id")
            or body.get("mac_address")
            or body.get("device_id")
            or ""
        )
        client_id = (
            request.headers.get("Client-Id")
            or request.headers.get("client-id")
            or body.get("client_id")
            or ""
        )
        firmware_version = (
            request.headers.get("Firmware-Version")
            or (body.get("application") or {}).get("version")
            or body.get("firmware_version")
            or "0.5.0"
        )
        board = (
            request.headers.get("Board-Type")
            or (body.get("board") or {}).get("type")
            or body.get("board_type")
            or "esp32-s3-devkitc-1"
        )
        challenge = str(body.get("challenge") or request.headers.get("X-Challenge") or "").strip()
        bearer = extract_bearer_token(request.headers)
        remote_ip = request.remote or ""

        try:
            result = self.ota.handle_ota_bootstrap(
                device_id=str(device_id),
                client_id=str(client_id),
                firmware_version=str(firmware_version),
                board=str(board),
                bearer_token=bearer,
                challenge=challenge,
                server_base_url=self._server_base_url(request),
                remote_ip=remote_ip,
            )
            return web.json_response(result)
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)

    # ==================== Device WebSocket (/ws/v1/ & /xiaozhi/v1/) ====================

    async def handle_device_ws(self, request: web.Request) -> web.StreamResponse:
        bearer = extract_bearer_token(request.headers)
        dev_record = self.store.verify_device_token(bearer)
        if not dev_record:
            logger.warning("[WS] 拒绝未授权设备连接: %s", request.remote)
            return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)

        if gateway.ACTIVE_CONNECTIONS >= gateway.MAX_CONNECTIONS:
            return web.json_response({"status": "error", "msg": "gateway busy"}, status=503)

        ws = web.WebSocketResponse(heartbeat=20.0, max_msg_size=128 * 1024)
        await ws.prepare(request)

        remote_ip = request.remote or "127.0.0.1"
        header_dev_id = request.headers.get("Device-Id") or dev_record.get("device_id") or ""
        dev_name = dev_record.get("name", "桌面智能屏")

        adapter = _AiohttpWsAdapter(ws, remote_ip)
        session = gateway.ClientSession(adapter, device_id=header_dev_id, device_name=dev_name)

        gateway.ACTIVE_CONNECTIONS += 1
        if isinstance(gateway.ACTIVE_SESSIONS, dict):
            gateway.ACTIVE_SESSIONS[session.session_id] = session
        else:
            gateway.ACTIVE_SESSIONS.add(session)
        session.telemetry_task = asyncio.create_task(session.telemetry_loop())
        wake_task: Optional[asyncio.Task] = None

        if not dev_record.get("legacy") and header_dev_id:
            self.store.touch_device(header_dev_id, ip=remote_ip)

        logger.info("✅ [设备上线] %s (%s) IP=%s Path=%s", dev_name, header_dev_id, remote_ip, request.path)

        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                    except Exception:
                        continue
                    mtype = data.get("type", "")

                    if mtype == "hello":
                        fw = str(data.get("firmware") or "")
                        board = str(data.get("board") or "")
                        session.firmware_version = fw
                        session.board = board
                        if not dev_record.get("legacy") and header_dev_id:
                            self.store.touch_device(header_dev_id, ip=remote_ip, firmware_version=fw, board=board)
                        await session.send_json(
                            {
                                "type": "hello",
                                "transport": "websocket",
                                "session_id": session.session_id,
                                "server_version": SERVER_VERSION,
                                "audio_params": {
                                    "format": "pcm",
                                    "sample_rate": 16000,
                                    "channels": 1,
                                    "frame_duration": 60,
                                },
                            }
                        )
                        await self._push_sync_to_session(session)

                    elif mtype == "device_status":
                        session.device_telemetry = {
                            k: v for k, v in data.items() if k != "type"
                        }
                        session.device_telemetry["updated_at"] = int(time.time())
                        if data.get("firmware_version"):
                            session.firmware_version = str(data["firmware_version"])
                        if data.get("board"):
                            session.board = str(data["board"])
                        if not dev_record.get("legacy") and header_dev_id:
                            self.store.touch_device(header_dev_id, ip=remote_ip, firmware_version=session.firmware_version, board=session.board)

                    elif mtype == "listen":
                        state = data.get("state", "")
                        if state == "start":
                            logger.info("[LISTEN] 设备开始对话录音 (mode=%s)", data.get("mode", "auto"))
                            session.audio_buffer.clear()
                            session.is_aborted = False
                        elif state == "stop":
                            pcm_snapshot = bytes(session.audio_buffer)
                            session.audio_buffer.clear()
                            logger.info("[LISTEN] 设备录音结束，共收到 %d 字节 PCM (%.2fs)", len(pcm_snapshot), len(pcm_snapshot) / 32000.0)
                            if not session.allow_request():
                                await session.send_json({"type": "tts", "state": "stop"})
                                continue
                            await session.start_active_task(lambda pcm=pcm_snapshot: session.process_user_audio(pcm))

                    elif mtype == "abort":
                        await session.handle_abort()

                    elif mtype == "wake_start":
                        session.audio_buffer.clear()

                    elif mtype == "wake_check":
                        pcm_bytes = bytes(session.audio_buffer)
                        session.audio_buffer.clear()
                        if not session.allow_request():
                            await session.send_json({"type": "wake_check", "wake": False, "text": ""})
                            continue
                        if wake_task and not wake_task.done():
                            wake_task.cancel()
                        wake_task = asyncio.create_task(session.handle_wake_check(pcm_bytes))

                    elif mtype in {"query", "text"}:
                        q_text = str(data.get("text", "")).strip()[:512]
                        if q_text:
                            if not session.allow_request():
                                await session.send_json({"type": "tts", "state": "stop"})
                                continue
                            logger.info("[QUERY] 收到文本提问 (%d chars)", len(q_text))
                            await session.start_active_task(lambda q=q_text: session.process_user_query(q))

                    elif mtype == "iphone_action_result":
                        session.complete_device_request(data)

                elif msg.type == aiohttp.WSMsgType.BINARY:
                    if len(session.audio_buffer) + len(msg.data) > gateway.MAX_AUDIO_BYTES:
                        session.audio_buffer.clear()
                        await ws.close(code=1009, message=b"Audio buffer too large")
                        break
                    session.audio_buffer.extend(msg.data)

                elif msg.type in (aiohttp.WSMsgType.ERROR, aiohttp.WSMsgType.CLOSE):
                    break
        finally:
            logger.info("❌ [设备下线] %s (%s) IP=%s", dev_name, header_dev_id, remote_ip)
            gateway.ACTIVE_CONNECTIONS = max(0, gateway.ACTIVE_CONNECTIONS - 1)
            if isinstance(gateway.ACTIVE_SESSIONS, dict):
                gateway.ACTIVE_SESSIONS.pop(session.session_id, None)
            else:
                gateway.ACTIVE_SESSIONS.discard(session)
            jobs = [j for j in (wake_task, session.telemetry_task, session.active_task) if j]
            for j in jobs:
                if not j.done():
                    j.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            for fut in list(session.device_requests.values()):
                if not fut.done():
                    fut.set_exception(ConnectionError("device disconnected"))
            session.device_requests.clear()

        return ws

    # ==================== Providers & Hot-Reload Settings ====================

    async def handle_providers_presets(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "status": "ok",
                "presets": get_presets_payload(),
                "ocr_templates": list(OCR_TEMPLATES.values()),
            }
        )

    async def handle_providers_test(self, request: web.Request) -> web.Response:
        # Allowed during setup wizard OR when authenticated
        if self.store.is_initialized() and not self._is_console_authenticated(request):
            return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)

        kind = str(body.get("kind", "llm")).strip().lower()
        settings = self.store.get_all_settings()

        if kind in {"llm", "vlm"}:
            stored = settings.get(kind, {})
            api_key = str(body.get("api_key", "")).strip()
            if not api_key or "..." in api_key:
                api_key = stored.get("api_key", "")
                if not api_key and kind == "vlm":
                    api_key = settings.get("llm", {}).get("api_key", "")
            base_url = str(body.get("base_url") or stored.get("base_url") or "").strip()
            model = str(body.get("model") or stored.get("model") or "").strip()
            provider = str(body.get("provider") or stored.get("provider") or "custom").strip()
            res = await test_llm_connection(base_url=base_url, api_key=api_key, model=model, provider=provider)
            return web.json_response(res)

        if kind == "tts":
            voice = str(body.get("voice") or "zh-CN-XiaoxiaoNeural").strip()
            tts_cfg = resolve_effective_tts(settings)
            if body.get("provider"):
                tts_cfg["provider"] = str(body["provider"])
            if body.get("base_url"):
                tts_cfg["base_url"] = str(body["base_url"])
            if body.get("api_key") and "..." not in str(body["api_key"]):
                tts_cfg["api_key"] = str(body["api_key"])
            if body.get("model"):
                tts_cfg["model"] = str(body["model"])
            t0 = time.monotonic()
            try:
                audio, mime = await synthesize_browser_audio("你好，语音合成连接测试成功。", voice, tts_cfg=tts_cfg)
                return web.json_response(
                    {"ok": True, "latency_ms": int((time.monotonic() - t0) * 1000), "bytes": len(audio), "mime": mime}
                )
            except Exception as exc:
                return web.json_response({"ok": False, "error": str(exc)})

        return web.json_response({"ok": False, "error": f"不支持的测试类型: {kind}"}, status=400)

    async def handle_settings_get(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return web.json_response({"status": "ok", "settings": self.store.get_public_settings()})

    async def handle_settings_update(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"status": "error", "msg": "json object required"}, status=400)

        if "legacy_gateway_token" in body:
            tok = str(body.get("legacy_gateway_token") or "").strip()
            if tok and len(tok) < 16:
                return web.json_response({"status": "error", "msg": "兼容令牌至少 16 位"}, status=400)
            self.store.set_legacy_gateway_token(tok)

        plugins_patch = body.get("plugins")
        if (
            isinstance(plugins_patch, dict)
            and plugins_patch.get("iphone_vision_enabled")
            and not self.store.get_legacy_gateway_token()
        ):
            self.store.set_legacy_gateway_token(secrets.token_hex(16))

        self.store.update_settings(body)
        if "weather" in body:
            asyncio.create_task(self.broadcast_weather(force=True))
        if "weather" in body or "assistant" in body:
            asyncio.create_task(self.broadcast_config_sync())

        return web.json_response({"status": "ok", "settings": self.store.get_public_settings(), "msg": "配置已保存并立即热生效"})

    # ==================== Devices & 6-Digit Activation ====================

    async def handle_devices_list(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        devices = self.store.list_devices()
        active_by_id = {getattr(s, "device_id", ""): s for s in gateway.get_active_sessions()}
        enriched = []
        for dev in devices:
            sess = active_by_id.get(dev["device_id"])
            enriched.append(
                {
                    **dev,
                    "online": sess is not None,
                    "session_id": sess.session_id if sess else "",
                    "telemetry": sess.device_telemetry if sess else {},
                }
            )
        # Include any legacy device currently connected
        for sess in gateway.get_active_sessions():
            if not any(d["device_id"] == sess.device_id for d in enriched):
                enriched.append(
                    {
                        "device_id": sess.device_id,
                        "name": sess.device_name,
                        "board": sess.board or "esp32-s3-devkitc-1",
                        "firmware_version": sess.firmware_version or "0.4.x",
                        "last_ip": sess.device_ip,
                        "online": True,
                        "legacy": True,
                        "session_id": sess.session_id,
                        "config": {},
                        "telemetry": sess.device_telemetry,
                    }
                )
        return web.json_response(
            {
                "status": "ok",
                "devices": enriched,
                "pending_activations": self.store.list_pending_activations(),
            }
        )

    async def handle_device_activate(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        code = str(body.get("code", "")).strip()
        name = str(body.get("name", "")).strip()
        try:
            device = self.store.claim_activation_code(code, device_name=name)
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        return web.json_response(
            {"status": "ok", "device": device, "msg": f"设备「{device['name']}」绑定成功！桌面屏将在数秒内自动上线。"}
        )

    async def handle_device_patch(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        device_id = request.match_info["device_id"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        cfg_patch = {}
        for k in ("volume", "brightness", "auto_carousel", "night_auto_theme"):
            if k in body:
                cfg_patch[k] = body[k]
        if "pet_theme" in body:
            theme_slug = str(body["pet_theme"]).strip().lower()
            if theme_slug not in VALID_PET_THEMES:
                return web.json_response({"status": "error", "msg": f"不支持的宠物主题: {theme_slug}"}, status=400)
            cfg_patch["pet_theme"] = theme_slug
        updated = self.store.update_device_meta(device_id, name=body.get("name"), config_patch=cfg_patch or None)
        if not updated:
            return web.json_response({"status": "error", "msg": "设备不存在"}, status=404)
        for sess in self._find_sessions_for_device(device_id):
            if "volume" in cfg_patch:
                await sess.send_json({"type": "iot", "command": "set_volume", "volume": int(cfg_patch["volume"])})
            if "brightness" in cfg_patch:
                await sess.send_json({"type": "iot", "command": "set_brightness", "brightness": int(cfg_patch["brightness"])})
            if "auto_carousel" in cfg_patch:
                await sess.send_json({"type": "iot", "command": "set_carousel", "enabled": bool(cfg_patch["auto_carousel"])})
            if "pet_theme" in cfg_patch or "night_auto_theme" in cfg_patch:
                theme_msg: dict[str, Any] = {"type": "iot", "command": "set_theme"}
                if "pet_theme" in cfg_patch:
                    theme_msg["pet_theme"] = cfg_patch["pet_theme"]
                if "night_auto_theme" in cfg_patch:
                    theme_msg["night_auto_theme"] = bool(cfg_patch["night_auto_theme"])
                await sess.send_json(theme_msg)
        return web.json_response({"status": "ok", "device": updated})

    async def handle_device_delete(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        device_id = request.match_info["device_id"]
        removed = self.store.delete_device(device_id)
        for sess in self._find_sessions_for_device(device_id):
            try:
                await sess.send_json({"type": "iot", "command": "unbind"})
                await sess.ws.close(code=4001, reason="device unbound")
            except Exception:
                pass
        if not removed:
            return web.json_response({"status": "error", "msg": "设备不存在"}, status=404)
        return web.json_response({"status": "ok", "msg": "设备已解绑并断开连接"})

    async def handle_device_command(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        device_id = request.match_info["device_id"]
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        command = str(body.get("command", "")).strip()
        targets = self._find_sessions_for_device(device_id)
        if not targets:
            return web.json_response({"status": "error", "msg": "目标设备当前不在线"}, status=503)

        if command == "say":
            text = str(body.get("text", "")).strip()[:512]
            if not text:
                return web.json_response({"status": "error", "msg": "请输入播报文字"}, status=400)
            if any(gateway.speech_is_busy(s) for s in targets):
                return web.json_response({"status": "busy", "msg": "设备正在对话或播报，请稍后再试"}, status=409)
            ok = await gateway.play_external_speech(targets, text)
            return web.json_response({"status": "ok" if ok else "error"}, status=200 if ok else 502)

        if command == "chat":
            text = str(body.get("text", "")).strip()[:512]
            if not text:
                return web.json_response({"status": "error", "msg": "请输入对话内容"}, status=400)
            for s in targets:
                await s.start_active_task(lambda sess=s, q=text: sess.process_user_query(q))
            return web.json_response({"status": "ok"})

        allowed_iot = {
            "set_volume", "set_brightness", "switch_view", "set_carousel", "set_theme",
            "test_speaker", "reboot", "enter_portal",
            "ota_update", "diag_start", "diag_stop",
        }
        if command not in allowed_iot:
            return web.json_response({"status": "error", "msg": f"不支持的指令: {command}"}, status=400)

        msg = {"type": "iot", "command": command}
        for k, v in body.items():
            if k != "command":
                msg[k] = v
        if command == "set_theme":
            patch: dict[str, Any] = {}
            if "pet_theme" in body:
                theme_slug = str(body["pet_theme"]).strip().lower()
                if theme_slug not in VALID_PET_THEMES:
                    return web.json_response({"status": "error", "msg": f"不支持的宠物主题: {theme_slug}"}, status=400)
                msg["pet_theme"] = theme_slug
                patch["pet_theme"] = theme_slug
            if "night_auto_theme" in body:
                val = bool(body["night_auto_theme"])
                msg["night_auto_theme"] = val
                patch["night_auto_theme"] = val
            if patch:
                self.store.update_device_meta(device_id, config_patch=patch)
        if command == "set_volume" and "volume" in body:
            self.store.update_device_meta(device_id, config_patch={"volume": int(body["volume"])})
        if command == "set_brightness" and "brightness" in body:
            self.store.update_device_meta(device_id, config_patch={"brightness": int(body["brightness"])})
        if command == "set_carousel" and "enabled" in body:
            self.store.update_device_meta(device_id, config_patch={"auto_carousel": bool(body["enabled"])})

        for s in targets:
            await s.send_json(msg)
        return web.json_response({"status": "ok", "command": command})

    # ==================== Persona & Dual-Mode Voice Preview ====================

    async def handle_persona_get(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        gateway.PERSONA_MANAGER.set_custom_personas(self.store.list_custom_personas())
        cat = gateway.PERSONA_MANAGER.get_public_catalog()
        return web.json_response(
            {
                "status": "ok",
                "config": gateway.PERSONA_MANAGER.get_config(),
                "presets": cat["presets"],
                "voices": cat["voices"],
                "device_online": len(gateway.get_active_sessions()) > 0,
            }
        )

    async def handle_persona_update(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        gateway.PERSONA_MANAGER.set_custom_personas(self.store.list_custom_personas())
        patch: dict[str, Any] = {}
        if "persona_id" in body:
            pid = gateway.PERSONA_MANAGER.resolve_persona_id(str(body["persona_id"]))
            if not pid:
                return web.json_response({"status": "error", "msg": "未知的角色设定"}, status=400)
            patch["persona_id"] = pid
        if "voice" in body and body["voice"] is not None:
            v = str(body["voice"]).strip()
            if v not in VOICE_BY_ID and not v.startswith("openai:"):
                v = resolve_voice_from_hint(v) or ""
            if not v:
                return web.json_response({"status": "error", "msg": "不支持的音色"}, status=400)
            patch["voice"] = v
        for key in ("rate_pct", "pitch_hz", "user_title", "custom_prompt"):
            if key in body and body[key] is not None:
                patch[key] = body[key]

        apply_preset = bool(body.get("apply_preset_voice", False))
        new_cfg, changed = gateway.PERSONA_MANAGER.update(patch, apply_preset_voice=apply_preset)
        self.store.update_settings(
            {
                "tts": {
                    "voice": new_cfg["voice"],
                    "rate_pct": new_cfg["rate_pct"],
                    "pitch_hz": new_cfg["pitch_hz"],
                }
            }
        )
        if changed:
            for s in gateway.get_active_sessions():
                if hasattr(s, "chat_history"):
                    s.chat_history.clear()
        return web.json_response({"status": "ok", "config": new_cfg, "persona_changed": changed})

    async def handle_persona_custom_upsert(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
            item = self.store.upsert_custom_persona(body)
        except Exception as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        gateway.PERSONA_MANAGER.set_custom_personas(self.store.list_custom_personas())
        return web.json_response({"status": "ok", "persona": item})

    async def handle_persona_custom_delete(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        pid = request.match_info["persona_id"]
        if pid in PERSONA_BY_ID:
            return web.json_response({"status": "error", "msg": "内置角色不可删除"}, status=400)
        deleted = self.store.delete_custom_persona(pid)
        gateway.PERSONA_MANAGER.set_custom_personas(self.store.list_custom_personas())
        if not deleted:
            return web.json_response({"status": "error", "msg": "角色不存在"}, status=404)
        return web.json_response({"status": "ok"})

    async def handle_tts_preview_audio(self, request: web.Request) -> web.Response:
        """Browser-side instant audio preview (works even with no ESP32 connected!)."""
        if self.store.is_initialized() and not self._is_console_authenticated(request):
            return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)

        override = {
            k: body[k] for k in ("voice", "rate_pct", "pitch_hz") if body.get(k) is not None
        }
        voice, rate, pitch = gateway.PERSONA_MANAGER.get_tts_params(override)
        pid = str(body.get("persona_id") or "").strip() or None
        text = str(body.get("text") or "").strip()[:160] or gateway.PERSONA_MANAGER.get_preview_text(pid)
        tts_cfg = resolve_effective_tts(self.store.get_all_settings())

        try:
            audio_bytes, mime = await synthesize_browser_audio(text, voice, rate=rate, pitch=pitch, tts_cfg=tts_cfg)
            return web.Response(body=audio_bytes, content_type=mime, headers={"Cache-Control": "no-store"})
        except Exception as exc:
            return web.json_response({"status": "error", "msg": f"试听合成失败: {exc}"}, status=502)

    async def handle_persona_preview_device(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        targets = gateway.get_active_sessions()
        if not targets:
            return web.json_response({"status": "error", "msg": "桌面设备未在线，可使用「浏览器试听」"}, status=503)
        if any(gateway.speech_is_busy(s) for s in targets):
            return web.json_response({"status": "busy", "msg": "设备正在对话或播报，请稍后再试"}, status=409)
        override = {k: body[k] for k in ("voice", "rate_pct", "pitch_hz") if body.get(k) is not None}
        pid = str(body.get("persona_id") or "").strip() or None
        text = str(body.get("text") or "").strip()[:160] or gateway.PERSONA_MANAGER.get_preview_text(pid)
        ok = await gateway.play_external_speech(targets, text, override)
        if not ok:
            return web.json_response({"status": "error", "msg": "实机播报失败，请检查 TTS 配置"}, status=502)
        return web.json_response({"status": "ok", "text": text})

    # ==================== Schedules & Multi-Template OCR ====================

    async def handle_schedules_list(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return web.json_response({"status": "ok", "items": self.store.list_schedules()})

    async def handle_schedules_add(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
            raw_text = str(body.get("text", "")).strip()
            norm = gateway.normalize_schedule_title(raw_text, gateway.beijing_now())
            item = self.store.add_schedule(norm)
        except Exception as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        await self.broadcast_schedules()
        return web.json_response({"status": "ok", "item": item, "items": self.store.list_schedules()})

    async def handle_schedules_batch(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
            raw_items = body.get("items") or []
            if not isinstance(raw_items, list):
                raise ValueError("items 必须是数组")
            now_dt = gateway.beijing_now()
            texts = []
            for entry in raw_items:
                t = entry.get("text", "") if isinstance(entry, dict) else str(entry)
                t = t.strip()
                if t:
                    texts.append(gateway.normalize_schedule_title(t, now_dt))
            items = self.store.add_schedules_batch(texts, replace=bool(body.get("replace", False)))
        except Exception as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        await self.broadcast_schedules()
        return web.json_response({"status": "ok", "items": items})

    async def handle_schedules_toggle(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            sid = int(request.match_info["schedule_id"])
        except ValueError:
            return web.json_response({"status": "error", "msg": "invalid id"}, status=400)
        item = self.store.toggle_schedule(sid)
        if not item:
            return web.json_response({"status": "error", "msg": "日程不存在"}, status=404)
        await self.broadcast_schedules()
        return web.json_response({"status": "ok", "item": item})

    async def handle_schedules_delete(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            sid = int(request.match_info["schedule_id"])
        except ValueError:
            return web.json_response({"status": "error", "msg": "invalid id"}, status=400)
        ok = self.store.delete_schedule(sid)
        if not ok:
            return web.json_response({"status": "error", "msg": "日程不存在"}, status=404)
        await self.broadcast_schedules()
        return web.json_response({"status": "ok"})

    async def handle_schedules_clear(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        self.store.clear_schedules()
        await self.broadcast_schedules()
        return web.json_response({"status": "ok"})

    async def handle_ocr(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
        name = str(body.get("name", "")).strip()[:60]
        image_url = str(body.get("image", "") or "").strip()
        raw_text = str(body.get("raw_text", "") or "").strip()
        file_b64 = str(body.get("file_b64", "") or "").strip()
        file_name = str(body.get("file_name", "") or "").strip()[:120]
        extra_instruction = str(body.get("extra_instruction", "") or "").strip()[:500]
        deep_refine = bool(body.get("deep_refine", False))

        if file_b64 and not raw_text:
            try:
                raw_bytes = base64.b64decode(file_b64)
                if len(raw_bytes) > 6 * 1024 * 1024:
                    return web.json_response({"status": "error", "msg": "表格文件不能超过 6MB"}, status=413)
                raw_text = extract_spreadsheet_text(file_name, raw_bytes)
            except Exception as exc:
                return web.json_response({"status": "error", "msg": f"表格文件读取失败: {exc}"}, status=400)

        if image_url:
            if not image_url.startswith("data:image/") or len(image_url) > 8 * 1024 * 1024:
                return web.json_response({"status": "error", "msg": "请上传小于 8MB 的图片"}, status=413)
        elif not raw_text:
            return web.json_response({"status": "error", "msg": "请上传排班表图片、Excel(.xlsx/.csv) 或粘贴排班文本"}, status=400)

        settings = self.store.get_all_settings()
        asst = settings.get("assistant", {})
        tpl_id = str(body.get("template") or asst.get("ocr_template") or "general")

        try:
            session = await gateway.get_provider_session()
            result = await parse_schedule_with_llm(
                session,
                settings,
                image_url=image_url,
                raw_text=raw_text,
                name_filter=name,
                template_id=tpl_id,
                extra_instruction=extra_instruction,
                deep_refine=deep_refine,
                now_dt=gateway.beijing_now(),
                normalizer=gateway.normalize_schedule_title,
            )
            return web.json_response(result)
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        except Exception as exc:
            logger.error("[SCHEDULE PARSE] 大模型解析失败: %s", exc)
            return web.json_response({"status": "error", "msg": f"排班解析失败: {exc}"}, status=502)

    # ==================== Weather ====================

    async def handle_weather_search(self, request: web.Request) -> web.Response:
        if self.store.is_initialized() and not self._is_console_authenticated(request):
            return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)
        q = request.query.get("q", "")
        results = await self.weather.search_cities(q)
        return web.json_response({"status": "ok", "cities": results})

    async def handle_weather_current(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        force = request.method == "POST"
        data = await self.broadcast_weather(force=force)
        return web.json_response({"status": "ok", "weather": data})

    # ==================== Firmware HTTP OTA ====================

    async def handle_firmware_list(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return web.json_response({"status": "ok", "releases": self.store.list_firmwares()})

    async def handle_firmware_upload(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            reader = await request.multipart()
            version = ""
            board = "esp32-s3-devkitc-1"
            notes = ""
            file_bytes = bytearray()
            while True:
                part = await reader.next()
                if part is None:
                    break
                if part.name == "version":
                    version = (await part.text()).strip()
                elif part.name == "board":
                    board = (await part.text()).strip() or board
                elif part.name == "notes":
                    notes = (await part.text()).strip()
                elif part.name == "file":
                    while True:
                        chunk = await part.read_chunk(65536)
                        if not chunk:
                            break
                        file_bytes.extend(chunk)
                        if len(file_bytes) > 4 * 1024 * 1024:
                            raise ValueError("固件大小超过 4MB 限制")
            rel = self.ota.save_uploaded_firmware(bytes(file_bytes), version=version, board=board, notes=notes)
            return web.json_response({"status": "ok", "release": rel, "msg": f"固件 v{rel['version']} 已上传就绪"})
        except ValueError as exc:
            return web.json_response({"status": "error", "msg": str(exc)}, status=400)
        except Exception as exc:
            return web.json_response({"status": "error", "msg": f"上传失败: {exc}"}, status=500)

    async def handle_firmware_download(self, request: web.Request) -> web.StreamResponse:
        filename = request.match_info["filename"]
        path = self.ota.resolve_firmware_file(filename)
        if not path:
            return web.json_response({"status": "error", "msg": "firmware not found"}, status=404)
        return web.FileResponse(path)

    async def handle_firmware_push(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        try:
            body = await request.json()
        except Exception:
            body = {}
        if not isinstance(body, dict):
            return web.json_response({"status": "error", "msg": "固件推送参数无效"}, status=400)
        board = str(body.get("board") or "esp32-s3-devkitc-1")
        device_id = str(body.get("device_id") or "all")
        device_ids = body.get("device_ids")
        if device_ids is not None and (
            not isinstance(device_ids, list) or not device_ids
            or any(not isinstance(item, str) or not item or item == "all" for item in device_ids)
        ):
            return web.json_response({"status": "error", "msg": "请选择明确的推送设备"}, status=400)
        latest = self.store.get_latest_firmware(board)
        if not latest:
            return web.json_response({"status": "error", "msg": "该板型尚未上传固件包"}, status=404)
        expected_release = body.get("expected_release_id")
        if expected_release is not None and expected_release != latest["id"]:
            return web.json_response({"status": "error", "msg": "固件版本已变化，请重新打开推送窗口确认"}, status=409)
        requested_ids = set(device_ids) if device_ids is not None else None
        candidates = self._find_sessions_for_device("all" if requested_ids is not None else device_id)
        targets = []
        for session in candidates:
            if requested_ids is not None and session.device_id not in requested_ids:
                continue
            device = self.store.get_device(session.device_id) if not session.board else None
            session_board = session.board or (device or {}).get("board") or "esp32-s3-devkitc-1"
            if session_board == board:
                targets.append(session)
        if requested_ids is not None and {session.device_id for session in targets} != requested_ids:
            return web.json_response({"status": "error", "msg": "部分设备已离线或板型不匹配，请重新选择推送设备"}, status=409)
        if not targets:
            return web.json_response({"status": "error", "msg": "没有同板型的在线设备"}, status=503)
        if requested_ids is not None:
            targets = list({session.device_id: session for session in targets}.values())
        url = f"{self._server_base_url(request)}/api/firmware/download/{latest['filename']}"
        command = {
            "type": "iot",
            "command": "ota_update",
            "version": latest["version"],
            "url": url,
            "sha256": latest["sha256"],
        }
        pushed = []
        failed = []
        for session in targets:
            try:
                await session.send_json(command)
                pushed.append(session.device_id)
            except ConnectionError:
                failed.append(session.device_id)
        if not pushed:
            return web.json_response({"status": "error", "msg": "设备连接已断开，未发送升级指令"}, status=503)
        return web.json_response({
            "status": "ok",
            "pushed_to": len(pushed),
            "pushed_device_ids": pushed,
            "failed_device_ids": failed,
            "version": latest["version"],
        })

    # ==================== Optional Plugins & Legacy Compatible Routes ====================

    async def handle_plugins_status(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        plugins = self.store.get_section("plugins")
        is_mac = platform.system() == "Darwin"
        vision_online = False
        vision_url = str(plugins.get("vision_url") or "http://127.0.0.1:8002").rstrip("/")
        if is_mac and plugins.get("iphone_vision_enabled"):
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=1.5)) as sess:
                    async with sess.get(f"{vision_url}/healthz") as resp:
                        vision_online = resp.status == 200
            except Exception:
                vision_online = False
        return web.json_response(
            {
                "status": "ok",
                "platform": platform.system(),
                "pc_monitor": {
                    "enabled": bool(plugins.get("pc_monitor_enabled", True)),
                    "telemetry": gateway.get_system_telemetry(),
                },
                "iphone_vision": {
                    "supported": is_mac,
                    "enabled": bool(plugins.get("iphone_vision_enabled", False)),
                    "online": vision_online,
                    "url": vision_url,
                },
            }
        )

    async def handle_healthz(self, request: web.Request) -> web.Response:
        pcfg = gateway.PERSONA_MANAGER.get_config()
        llm = resolve_effective_llm(self.store.get_all_settings())
        asr = resolve_effective_asr(self.store.get_all_settings())
        return web.json_response(
            {
                "status": "ok",
                "version": SERVER_VERSION,
                "uptime_sec": int(time.time() - self.started_at),
                "initialized": self.store.is_initialized(),
                "active_connections": gateway.ACTIVE_CONNECTIONS,
                "provider": llm["provider"],
                "model": llm["model"],
                "asr_provider": asr["provider"],
                "voice": pcfg["voice"],
                "persona_id": pcfg["persona_id"],
            }
        )

    async def handle_legacy_say(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return await self._delegate_with_legacy_auth(request, gateway.handle_say)

    async def handle_legacy_device_action(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return await self._delegate_with_legacy_auth(request, gateway.handle_device_action)

    async def handle_legacy_device_status(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return await self._delegate_with_legacy_auth(request, gateway.handle_device_status)

    async def handle_legacy_bridge(self, request: web.Request) -> web.Response:
        denied = self._require_console_auth(request)
        if denied:
            return denied
        return await self._delegate_with_legacy_auth(request, gateway.handle_bridge_proxy)

    async def _delegate_with_legacy_auth(self, request: web.Request, handler) -> web.Response:
        # Temporarily allow authenticated console/device requests through gateway handlers
        orig_valid = gateway.token_is_valid
        gateway.token_is_valid = lambda _tok: True
        try:
            return await handler(request)
        finally:
            gateway.token_is_valid = orig_valid

    # ==================== Application Builder ====================

    def create_web_app(self) -> web.Application:
        app = web.Application(client_max_size=16 * 1024 * 1024)

        # Static Console
        app.router.add_get("/", self.handle_index)
        if STATIC_DIR.is_dir():
            app.router.add_static("/static", STATIC_DIR, show_index=False)

        # Device WebSocket (new unified path + legacy XiaoZhi path on the SAME port)
        app.router.add_get("/ws/v1/", self.handle_device_ws)
        app.router.add_get("/ws/v1", self.handle_device_ws)
        app.router.add_get("/xiaozhi/v1/", self.handle_device_ws)
        app.router.add_get("/xiaozhi/v1", self.handle_device_ws)

        # OTA Bootstrap & 6-Digit Activation
        app.router.add_post("/api/ota", self.handle_ota)
        app.router.add_post("/api/ota/", self.handle_ota)
        app.router.add_post("/xiaozhi/ota", self.handle_ota)
        app.router.add_post("/xiaozhi/ota/", self.handle_ota)

        # Setup Wizard & Auth
        app.router.add_get("/api/setup/status", self.handle_setup_status)
        app.router.add_post("/api/setup/complete", self.handle_setup_complete)
        app.router.add_post("/api/auth/login", self.handle_auth_login)
        app.router.add_post("/api/auth/logout", self.handle_auth_logout)
        app.router.add_post("/api/auth/change_password", self.handle_change_password)

        # Providers & Hot-Reload Settings
        app.router.add_get("/api/providers/presets", self.handle_providers_presets)
        app.router.add_post("/api/providers/test", self.handle_providers_test)
        app.router.add_get("/api/settings", self.handle_settings_get)
        app.router.add_post("/api/settings", self.handle_settings_update)

        # Devices
        app.router.add_get("/api/devices", self.handle_devices_list)
        app.router.add_post("/api/devices/activate", self.handle_device_activate)
        app.router.add_patch("/api/devices/{device_id}", self.handle_device_patch)
        app.router.add_delete("/api/devices/{device_id}", self.handle_device_delete)
        app.router.add_post("/api/devices/{device_id}/command", self.handle_device_command)

        # Persona & Dual-Mode Voice Preview
        app.router.add_get("/api/persona", self.handle_persona_get)
        app.router.add_post("/api/persona", self.handle_persona_update)
        app.router.add_post("/api/persona/custom", self.handle_persona_custom_upsert)
        app.router.add_delete("/api/persona/custom/{persona_id}", self.handle_persona_custom_delete)
        app.router.add_post("/api/tts/preview_audio", self.handle_tts_preview_audio)
        app.router.add_post("/api/persona/preview", self.handle_persona_preview_device)

        # Schedules & OCR
        app.router.add_get("/api/schedules", self.handle_schedules_list)
        app.router.add_post("/api/schedules", self.handle_schedules_add)
        app.router.add_post("/api/schedules/batch", self.handle_schedules_batch)
        app.router.add_post("/api/schedules/{schedule_id}/toggle", self.handle_schedules_toggle)
        app.router.add_delete("/api/schedules/{schedule_id}", self.handle_schedules_delete)
        app.router.add_delete("/api/schedules", self.handle_schedules_clear)
        app.router.add_post("/api/ocr", self.handle_ocr)
        app.router.add_post("/api/schedules/parse", self.handle_ocr)

        # Weather
        app.router.add_get("/api/weather/search", self.handle_weather_search)
        app.router.add_get("/api/weather/current", self.handle_weather_current)
        app.router.add_post("/api/weather/refresh", self.handle_weather_current)

        # HTTP Firmware OTA
        app.router.add_get("/api/firmware", self.handle_firmware_list)
        app.router.add_post("/api/firmware/upload", self.handle_firmware_upload)
        app.router.add_get("/api/firmware/download/{filename}", self.handle_firmware_download)
        app.router.add_post("/api/firmware/push", self.handle_firmware_push)

        # Plugins & Legacy API Compatibility
        app.router.add_get("/api/plugins/status", self.handle_plugins_status)
        app.router.add_post("/api/say", self.handle_legacy_say)
        app.router.add_post("/api/device/iphone_action", self.handle_legacy_device_action)
        app.router.add_get("/api/device/status", self.handle_legacy_device_status)
        app.router.add_get("/api/iphone/bridge/{tail:.*}", self.handle_legacy_bridge)
        app.router.add_post("/api/iphone/bridge/{tail:.*}", self.handle_legacy_bridge)
        app.router.add_get("/healthz", self.handle_healthz)

        app.on_startup.append(self._on_startup)
        app.on_cleanup.append(self._on_cleanup)
        return app

    async def _on_startup(self, app: web.Application) -> None:
        if self.enable_discovery:
            await self.discovery.start()
        self._weather_task = asyncio.create_task(self._weather_background_loop())

    async def _on_cleanup(self, app: web.Application) -> None:
        if self._weather_task and not self._weather_task.done():
            self._weather_task.cancel()
            await asyncio.gather(self._weather_task, return_exceptions=True)
        await self.discovery.stop()
        if gateway._PROVIDER_SESSION and not gateway._PROVIDER_SESSION.closed:
            await gateway._PROVIDER_SESSION.close()


async def run_server() -> None:
    port = int(os.environ.get("PORT", "8000"))
    bind_host = os.environ.get("GATEWAY_BIND", "0.0.0.0")
    srv = SmartDeskServer(port=port, bind_host=bind_host, enable_discovery=True)
    app = srv.create_web_app()
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, bind_host, port)
    await site.start()

    lan_ip = detect_lan_ip()
    print("=" * 66)
    print(f" 🚀 SmartDeskDisplay Unified Server v{SERVER_VERSION}")
    print("=" * 66)
    print(f" 统一 Web 控制台:  http://localhost:{port}")
    print(f" 局域网访问地址:   http://{lan_ip}:{port}")
    print(f" 设备 OTA 引导:    http://{lan_ip}:{port}/api/ota")
    print(f" 设备 WebSocket:   ws://{lan_ip}:{port}/ws/v1/")
    print(f" 局域网自动发现:   UDP :18000 + mDNS _smartdesk._tcp.local")
    if not srv.store.is_initialized():
        print(" 状态:             首次启动！请用浏览器打开控制台完成 1 分钟引导配置")
    else:
        print(" 状态:             已就绪，等待桌面屏自动发现与上线...")
    print("=" * 66)

    try:
        await asyncio.Future()
    finally:
        await runner.cleanup()


if __name__ == "__main__":
    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        print("\n[SmartDeskServer] 已安全停止。")
