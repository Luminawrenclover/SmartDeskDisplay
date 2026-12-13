#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Native iOS WebDriverAgent (WDA) driver for SmartDeskDisplay.

Provides direct, zero-mirroring iOS control via XCUITest / WebDriverAgent:
- Instant app launch / activate by iOS Bundle ID (no Spotlight needed)
- Direct native screenshot capture (works with iPhone screen unlocked/awake)
- Native iOS Accessibility UI Tree extraction (buttons, icons, inputs, labels)
- Millisecond precise touch tap / double-tap / drag / swipe
- Native UTF-8 Chinese text input (no pinyin conversion, no clipboard hacks)
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import pathlib
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Any

import aiohttp
from PIL import Image

logger = logging.getLogger("iphone-wda")

WDA_URL = os.environ.get("WDA_URL", "http://127.0.0.1:8100").rstrip("/")

# 常用中文/英文 App 名称 -> iOS Bundle ID 精确映射，支持毫秒级直启 App
APP_BUNDLE_IDS: dict[str, str] = {
    "微信": "com.tencent.xin",
    "weixin": "com.tencent.xin",
    "wechat": "com.tencent.xin",
    "美团": "com.meituan.imeituan",
    "meituan": "com.meituan.imeituan",
    "美团外卖": "com.meituan.itakeaway",
    "饿了么": "me.ele.ios.eleme",
    "eleme": "me.ele.ios.eleme",
    "高德": "com.autonavi.amap",
    "高德地图": "com.autonavi.amap",
    "gaode": "com.autonavi.amap",
    "地图": "com.autonavi.amap",
    "抖音": "com.ss.iphone.ugc.Aweme",
    "douyin": "com.ss.iphone.ugc.Aweme",
    "小红书": "com.xingin.discover",
    "xiaohongshu": "com.xingin.discover",
    "快手": "com.jiangjia.gif",
    "kuaishou": "com.jiangjia.gif",
    "淘宝": "com.taobao.taobao4iphone",
    "taobao": "com.taobao.taobao4iphone",
    "京东": "com.360buy.jdmobile",
    "jingdong": "com.360buy.jdmobile",
    "拼多多": "com.xunmeng.pinduoduo",
    "pinduoduo": "com.xunmeng.pinduoduo",
    "支付宝": "com.alipay.iphoneclient",
    "zhifubao": "com.alipay.iphoneclient",
    "哔哩哔哩": "tv.danmaku.bilianime",
    "b站": "tv.danmaku.bilianime",
    "bilibili": "tv.danmaku.bilianime",
    "网易云": "com.netease.cloudmusic",
    "网易云音乐": "com.netease.cloudmusic",
    "wangyiyun": "com.netease.cloudmusic",
    "qq音乐": "com.tencent.QQMusic",
    "qqmusic": "com.tencent.QQMusic",
    "滴滴": "com.xiaojukeji.didi",
    "滴滴出行": "com.xiaojukeji.didi",
    "didi": "com.xiaojukeji.didi",
    "大众点评": "com.dianping.dpscope",
    "瑞幸": "com.bjlc.luckincoffee",
    "瑞幸咖啡": "com.bjlc.luckincoffee",
    "星巴克": "com.starbucks.cn",
    "飞书": "com.bytedance.ee.lark",
    "feishu": "com.bytedance.ee.lark",
    "钉钉": "com.laiwang.DingTalk",
    "dingding": "com.laiwang.DingTalk",
    "携程": "ctrip.com",
    "携程旅行": "ctrip.com",
    "闲鱼": "com.taobao.fleamarket",
    "微博": "com.sina.weibo",
    "weibo": "com.sina.weibo",
    "知乎": "com.zhihu.ios",
    "zhihu": "com.zhihu.ios",
    "设置": "com.apple.Preferences",
    "settings": "com.apple.Preferences",
    "相册": "com.apple.mobileslideshow",
    "照片": "com.apple.mobileslideshow",
    "photos": "com.apple.mobileslideshow",
    "备忘录": "com.apple.mobilenotes",
    "notes": "com.apple.mobilenotes",
    "短信": "com.apple.MobileSMS",
    "信息": "com.apple.MobileSMS",
    "messages": "com.apple.MobileSMS",
    "电话": "com.apple.mobilephone",
    "phone": "com.apple.mobilephone",
    "相机": "com.apple.camera",
    "camera": "com.apple.camera",
    "时钟": "com.apple.mobiletimer",
    "闹钟": "com.apple.mobiletimer",
    "clock": "com.apple.mobiletimer",
    "日历": "com.apple.mobilecal",
    "天气": "com.apple.weather",
    "safari": "com.apple.mobilesafari",
    "浏览器": "com.apple.mobilesafari",
    "快捷指令": "com.apple.shortcuts",
}

# WDA 无障碍树中高价值可交互/语义节点类型
INTERACTIVE_TYPES = {
    "XCUIElementTypeButton",
    "XCUIElementTypeTextField",
    "XCUIElementTypeSecureTextField",
    "XCUIElementTypeSearchField",
    "XCUIElementTypeTextView",
    "XCUIElementTypeSwitch",
    "XCUIElementTypeLink",
    "XCUIElementTypeTab",
    "XCUIElementTypeCell",
    "XCUIElementTypeKey",
    "XCUIElementTypeSegmentedControl",
    "XCUIElementTypeSlider",
    "XCUIElementTypeMenuItem",
}

INFORMATIVE_TYPES = {
    "XCUIElementTypeStaticText",
    "XCUIElementTypeImage",
    "XCUIElementTypeIcon",
    "XCUIElementTypeOther",
}

SHORT_TYPE_LABELS = {
    "XCUIElementTypeButton": "Btn",
    "XCUIElementTypeTextField": "Input",
    "XCUIElementTypeSecureTextField": "PwdInput",
    "XCUIElementTypeSearchField": "Search",
    "XCUIElementTypeTextView": "TextArea",
    "XCUIElementTypeSwitch": "Switch",
    "XCUIElementTypeLink": "Link",
    "XCUIElementTypeTab": "Tab",
    "XCUIElementTypeCell": "Cell",
    "XCUIElementTypeStaticText": "Text",
    "XCUIElementTypeImage": "Icon",
    "XCUIElementTypeIcon": "AppIcon",
    "XCUIElementTypeKey": "Key",
}


class WDAError(RuntimeError):
    pass


@dataclass
class WDAElement:
    element_type: str
    label: str
    x_pt: float
    y_pt: float
    width_pt: float
    height_pt: float
    enabled: bool = True
    accessible: bool = True

    @property
    def short_type(self) -> str:
        return SHORT_TYPE_LABELS.get(self.element_type, self.element_type.replace("XCUIElementType", ""))

    @property
    def cx_pt(self) -> float:
        return self.x_pt + self.width_pt / 2.0

    @property
    def cy_pt(self) -> float:
        return self.y_pt + self.height_pt / 2.0


def resolve_bundle_id(app_name: str) -> str:
    clean = (app_name or "").strip()
    if not clean:
        return ""
    if "." in clean and clean.isascii():
        return clean
    return APP_BUNDLE_IDS.get(clean, APP_BUNDLE_IDS.get(clean.lower(), ""))


def parse_wda_xml_source(
    xml_text: str,
    screen_w: float,
    screen_h: float,
    max_elements: int = 75,
) -> list[WDAElement]:
    """解析 WDA /source?format=xml 的无障碍控件树，提取可见的按钮、输入框、图标和文本。"""
    if not xml_text or not xml_text.strip():
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning(f"[WDA XML] 解析失败: {exc}")
        return []

    sw = max(1.0, float(screen_w))
    sh = max(1.0, float(screen_h))
    candidates: list[tuple[int, WDAElement]] = []
    seen_buckets: set[tuple[int, int, str]] = set()

    for node in root.iter():
        tag = node.tag
        if tag not in INTERACTIVE_TYPES and tag not in INFORMATIVE_TYPES:
            continue
        if node.attrib.get("visible", "false").lower() != "true":
            continue
        enabled = node.attrib.get("enabled", "true").lower() == "true"
        accessible = node.attrib.get("accessible", "false").lower() == "true"

        try:
            x = float(node.attrib.get("x", "0"))
            y = float(node.attrib.get("y", "0"))
            w = float(node.attrib.get("width", "0"))
            h = float(node.attrib.get("height", "0"))
        except ValueError:
            continue

        # 过滤越界、过小或覆盖全屏的背景容器
        if w < 6 or h < 6:
            continue
        if x + w <= 0 or y + h <= 0 or x >= sw or y >= sh:
            continue
        if w >= sw * 0.96 and h >= sh * 0.72:
            continue

        raw_label = (
            node.attrib.get("label")
            or node.attrib.get("name")
            or node.attrib.get("value")
            or ""
        ).strip()
        placeholder = (node.attrib.get("placeholderValue") or "").strip()
        if not raw_label and placeholder:
            raw_label = placeholder

        # 对于纯文本输入框，哪怕当前为空白也要保留（比如微信空白聊天输入框！）
        is_input = tag in {
            "XCUIElementTypeTextField",
            "XCUIElementTypeSecureTextField",
            "XCUIElementTypeSearchField",
            "XCUIElementTypeTextView",
        }
        if not raw_label:
            if is_input:
                raw_label = "输入框"
            else:
                continue

        # 过滤掉纯容器 XCUIElementTypeOther（除非本身 accessible=true 且尺寸合理）
        if tag == "XCUIElementTypeOther" and (not accessible or w > sw * 0.85 or h > sh * 0.25):
            continue
        # 过滤超大列表整行容器，避免遮盖内部具体按钮
        if tag == "XCUIElementTypeCell" and h > sh * 0.35:
            continue

        clean_label = " ".join(raw_label.split())[:60]
        if not clean_label:
            continue

        # 位置+文本去重（同一控件常有 Button + StaticText 重叠，优先保留交互型）
        cx = x + w / 2.0
        cy = y + h / 2.0
        bucket = (int(round(cx / 18.0)), int(round(cy / 18.0)), clean_label.lower())
        if bucket in seen_buckets:
            continue
        seen_buckets.add(bucket)

        # 优先级：输入框(0) > 按钮/Tab/Link/Switch(1) > Icon/Cell(2) > StaticText(3)
        if is_input:
            prio = 0
        elif tag in INTERACTIVE_TYPES and tag != "XCUIElementTypeCell":
            prio = 1
        elif tag in {"XCUIElementTypeCell", "XCUIElementTypeImage", "XCUIElementTypeIcon"}:
            prio = 2
        else:
            prio = 3

        candidates.append((
            prio,
            WDAElement(
                element_type=tag,
                label=clean_label,
                x_pt=max(0.0, x),
                y_pt=max(0.0, y),
                width_pt=min(w, sw - max(0.0, x)),
                height_pt=min(h, sh - max(0.0, y)),
                enabled=enabled,
                accessible=accessible,
            ),
        ))

    # 优先保交互元素，再按从上到下、从左到右排列
    candidates.sort(key=lambda pair: (pair[0], int(pair[1].y_pt // 12), pair[1].x_pt))
    selected = [el for _, el in candidates[:max_elements]]
    selected.sort(key=lambda el: (int(el.y_pt // 12), el.x_pt))
    return selected


class WDAClient:
    """异步 WebDriverAgent 客户端（兼容 USB iproxy 与局域网 Wi-Fi 直连）。"""

    def __init__(self, base_url: str | None = None):
        self.base_url = (base_url or WDA_URL).rstrip("/")
        self.session_id: str = ""
        self._settings_applied_sid: str = ""
        self._window_size: tuple[float, float] = (393.0, 852.0)
        self._last_health_ts: float = 0.0
        self._last_health_ok: bool = False

    def set_base_url(self, url: str) -> None:
        clean = (url or "").strip().rstrip("/")
        if clean and clean != self.base_url:
            self.base_url = clean
            self.session_id = ""
            self._settings_applied_sid = ""
            self._last_health_ts = 0.0
            self._last_health_ok = False
            self._window_size = (393.0, 852.0)

    async def _request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
        timeout_sec: float = 12.0,
    ) -> dict[str, Any]:
        url = f"{self.base_url}{path}"
        timeout = aiohttp.ClientTimeout(total=timeout_sec, connect=2.5, sock_read=timeout_sec)
        try:
            async with session.request(method, url, json=json_body, timeout=timeout) as resp:
                text = await resp.text()
                try:
                    data = json.loads(text)
                except (json.JSONDecodeError, ValueError) as exc:
                    raise WDAError(f"WDA HTTP {resp.status} {path}: 返回无效 JSON") from exc
                if not isinstance(data, dict):
                    raise WDAError(f"WDA HTTP {resp.status} {path}: 返回格式无效")
                value = data.get("value")
                wire_status = data.get("status", 0)
                if (resp.status >= 400 or (isinstance(wire_status, int) and wire_status != 0)
                        or (isinstance(value, dict) and value.get("error"))):
                    raise WDAError(f"WDA HTTP {resp.status} {path}: {value}")
                return data
        except WDAError:
            raise
        except Exception as exc:
            raise WDAError(f"无法连接 WDA ({self.base_url}): {exc}") from exc

    async def status(self, session: aiohttp.ClientSession, timeout_sec: float = 2.5) -> dict[str, Any]:
        data = await self._request(session, "GET", "/status", timeout_sec=timeout_sec)
        val = data.get("value") or {}
        if data.get("sessionId"):
            self.session_id = str(data["sessionId"])
        self._last_health_ts = time.time()
        self._last_health_ok = True
        return {
            "ready": True,
            "url": self.base_url,
            "session_id": self.session_id,
            "ios": val.get("ios") or {},
            "os": val.get("os") or {},
            "build": val.get("build") or {},
            "state": val.get("state", "success"),
        }

    async def is_available(self, session: aiohttp.ClientSession, cache_ttl: float = 2.0) -> bool:
        now = time.time()
        if now - self._last_health_ts < cache_ttl:
            return self._last_health_ok
        try:
            await self.status(session, timeout_sec=1.8)
            return True
        except Exception:
            self._last_health_ts = now
            self._last_health_ok = False
            return False

    async def _apply_fast_settings(self, session: aiohttp.ClientSession, sid: str) -> None:
        """关闭等待动画空闲超时并限制控件树深度，使 /source 从 15s 提速至 ~50ms。"""
        if not sid or self._settings_applied_sid == sid:
            return
        try:
            await self._request(
                session,
                "POST",
                f"/session/{sid}/appium/settings",
                json_body={
                    "settings": {
                        "waitForIdleTimeout": 0,
                        "animationCoolOffTimeout": 0,
                        "snapshotMaxDepth": 20,
                        "customSnapshotTimeout": 3,
                        "shouldUseCompactResponses": True,
                    }
                },
                timeout_sec=3.0,
            )
            self._settings_applied_sid = sid
        except Exception as exc:
            logger.debug(f"[WDA SETTINGS] 忽略非致命设置异常: {exc}")

    async def ensure_session(self, session: aiohttp.ClientSession) -> str:
        if self.session_id:
            await self._apply_fast_settings(session, self.session_id)
            return self.session_id
        try:
            st = await self.status(session, timeout_sec=3.0)
            if st.get("session_id"):
                self.session_id = str(st["session_id"])
                await self._apply_fast_settings(session, self.session_id)
                return self.session_id
        except Exception:
            pass
        data = await self._request(
            session,
            "POST",
            "/session",
            json_body={"capabilities": {"alwaysMatch": {}, "firstMatch": [{}]}},
            timeout_sec=10.0,
        )
        sid = data.get("sessionId") or (data.get("value") or {}).get("sessionId")
        if not sid:
            raise WDAError(f"创建 WDA Session 失败: {data}")
        self.session_id = str(sid)
        await self._apply_fast_settings(session, self.session_id)
        return self.session_id

    async def _session_request(
        self,
        session: aiohttp.ClientSession,
        method: str,
        subpath: str,
        json_body: dict[str, Any] | None = None,
        timeout_sec: float = 12.0,
    ) -> dict[str, Any]:
        sid = await self.ensure_session(session)
        try:
            return await self._request(session, method, f"/session/{sid}{subpath}", json_body=json_body, timeout_sec=timeout_sec)
        except WDAError as exc:
            msg = str(exc).lower()
            if "invalid session" in msg or "session does not exist" in msg:
                self.session_id = ""
                sid = await self.ensure_session(session)
                return await self._request(session, method, f"/session/{sid}{subpath}", json_body=json_body, timeout_sec=timeout_sec)
            raise

    async def window_size(self, session: aiohttp.ClientSession, force_refresh: bool = False) -> tuple[float, float]:
        if not force_refresh and self._window_size != (393.0, 852.0):
            return self._window_size
        try:
            data = await self._session_request(session, "GET", "/window/size", timeout_sec=5.0)
            val = data.get("value") or {}
            w = float(val.get("width", 393.0))
            h = float(val.get("height", 852.0))
            if w > 100 and h > 100:
                self._window_size = (w, h)
        except Exception as exc:
            logger.debug(f"[WDA] 获取逻辑窗口尺寸回退默认值: {exc}")
        return self._window_size

    async def active_app_info(self, session: aiohttp.ClientSession) -> dict[str, str]:
        try:
            data = await self._request(session, "GET", "/wda/activeAppInfo", timeout_sec=2.5)
            val = data.get("value") or {}
            return {
                "bundle_id": str(val.get("bundleId", "")),
                "name": str(val.get("name", "")),
            }
        except Exception:
            return {"bundle_id": "", "name": ""}

    async def ensure_unlocked(self, session: aiohttp.ClientSession) -> None:
        try:
            data = await self._request(session, "GET", "/wda/locked", timeout_sec=2.5)
            if data.get("value") is True:
                await self._request(session, "POST", "/wda/unlock", json_body={}, timeout_sec=4.0)
        except Exception:
            pass

    async def screenshot(self, session: aiohttp.ClientSession, save_path: pathlib.Path | None = None) -> tuple[pathlib.Path, int, int]:
        """直接通过 WDA 抓取高清无损截屏并保存为 PNG，返回 (path, pixel_w, pixel_h)。"""
        data = await self._request(session, "GET", "/screenshot", timeout_sec=8.0)
        b64_str = str(data.get("value") or "").strip()
        if not b64_str:
            raise WDAError("WDA 返回空截屏数据")
        raw = base64.b64decode(b64_str)
        img = Image.open(io.BytesIO(raw)).convert("RGB")
        out_path = save_path or (pathlib.Path(tempfile.gettempdir()) / "smartdesk_iphone_latest.png")
        img.save(out_path, "PNG")
        return out_path, img.width, img.height

    async def get_ui_elements(self, session: aiohttp.ClientSession, max_elements: int = 75) -> tuple[list[WDAElement], float, float]:
        """抓取 iOS 原生无障碍 UI 树并提取可见按钮、输入框、图标和文本（带快速超时兜底）。"""
        sw, sh = await self.window_size(session, force_refresh=True)
        try:
            data = await self._request(session, "GET", "/source?format=xml", timeout_sec=4.5)
        except WDAError as exc:
            logger.warning(f"[WDA SOURCE] 获取无障碍树超时或失败，将交由本地 OCR 接管: {exc}")
            return [], sw, sh
        xml_text = str(data.get("value") or "")
        elements = parse_wda_xml_source(xml_text, sw, sh, max_elements=max_elements)
        return elements, sw, sh

    async def tap_norm(self, session: aiohttp.ClientSession, norm_x: float, norm_y: float) -> dict[str, Any]:
        sw, sh = await self.window_size(session)
        px = round(min(1.0, max(0.0, norm_x)) * sw, 1)
        py = round(min(1.0, max(0.0, norm_y)) * sh, 1)
        actions_payload = {
            "actions": [
                {
                    "type": "pointer",
                    "id": "finger1",
                    "parameters": {"pointerType": "touch"},
                    "actions": [
                        {"type": "pointerMove", "duration": 0, "x": px, "y": py},
                        {"type": "pointerDown", "button": 0},
                        {"type": "pause", "duration": 45},
                        {"type": "pointerUp", "button": 0},
                    ],
                }
            ]
        }
        try:
            await self._session_request(session, "POST", "/actions", json_body=actions_payload, timeout_sec=8.0)
        except WDAError as exc:
            if not any(term in str(exc).lower() for term in ("http 404", "http 405", "unknown command", "unsupported operation")):
                raise
            await self._session_request(session, "POST", "/wda/tap/0", json_body={"x": px, "y": py}, timeout_sec=8.0)
        return {"status": "ok", "action": "wda_tap", "x_pt": px, "y_pt": py}

    async def double_tap_norm(self, session: aiohttp.ClientSession, norm_x: float, norm_y: float) -> dict[str, Any]:
        sw, sh = await self.window_size(session)
        px = round(min(1.0, max(0.0, norm_x)) * sw, 1)
        py = round(min(1.0, max(0.0, norm_y)) * sh, 1)
        await self._session_request(session, "POST", "/wda/doubleTap", json_body={"x": px, "y": py}, timeout_sec=8.0)
        return {"status": "ok", "action": "wda_double_tap", "x_pt": px, "y_pt": py}

    async def swipe_norm(
        self,
        session: aiohttp.ClientSession,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        duration_sec: float = 0.35,
    ) -> dict[str, Any]:
        sw, sh = await self.window_size(session)
        payload = {
            "fromX": round(min(1.0, max(0.0, x1)) * sw, 1),
            "fromY": round(min(1.0, max(0.0, y1)) * sh, 1),
            "toX": round(min(1.0, max(0.0, x2)) * sw, 1),
            "toY": round(min(1.0, max(0.0, y2)) * sh, 1),
            "duration": max(0.1, min(2.0, float(duration_sec))),
        }
        await self._session_request(session, "POST", "/wda/dragfromtoforduration", json_body=payload, timeout_sec=10.0)
        return {"status": "ok", "action": "wda_swipe", **payload}

    async def type_text(
        self,
        session: aiohttp.ClientSession,
        text: str,
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        """原生精准中文输入：优先操作当前聚焦输入框（支持清空再输），回退 /wda/keys。"""
        if not text:
            return {"status": "ok", "action": "wda_type", "text": ""}

        if replace_existing:
            cleared = False
            try:
                active = await self._session_request(session, "GET", "/element/active", timeout_sec=5.0)
                val = active.get("value") or {}
                eid = val.get("ELEMENT") or val.get("element-6066-11e4-a52e-4f735466cecf")
                if eid:
                    await self._session_request(session, "POST", f"/element/{eid}/clear", json_body={}, timeout_sec=6.0)
                    cleared = True
                    await self._session_request(
                        session,
                        "POST",
                        f"/element/{eid}/value",
                        json_body={"text": text, "value": list(text)},
                        timeout_sec=10.0,
                    )
                    return {"status": "ok", "action": "wda_replace_type", "text": text}
            except WDAError as exc:
                # 输入可能已经生效，连接超时等结果不明的错误不得再次追加文本。
                if not any(term in str(exc).lower() for term in ("http 404", "http 405", "no such element", "unknown command", "unsupported operation")):
                    raise
                logger.debug(f"[WDA] active element clear/value 回退 wda/keys: {exc}")
            if not cleared:
                raise WDAError("无法确认已清空当前输入框，已停止覆盖输入以免重复追加文字")

        await self._session_request(
            session,
            "POST",
            "/wda/keys",
            json_body={"value": list(text), "frequency": 60},
            timeout_sec=12.0,
        )
        return {"status": "ok", "action": "wda_type", "text": text}

    async def press_key(self, session: aiohttp.ClientSession, combo: str) -> dict[str, Any]:
        low = (combo or "").strip().lower()
        if low in {"home", "cmd+h"}:
            return await self.home(session)
        if low in {"enter", "return"}:
            await self._session_request(session, "POST", "/wda/keys", json_body={"value": ["\n"]}, timeout_sec=8.0)
            return {"status": "ok", "action": "wda_key", "combo": low}
        if low in {"backspace", "delete"}:
            await self._session_request(session, "POST", "/wda/keys", json_body={"value": ["\b"]}, timeout_sec=8.0)
            return {"status": "ok", "action": "wda_key", "combo": low}
        if low == "space":
            await self._session_request(session, "POST", "/wda/keys", json_body={"value": [" "]}, timeout_sec=8.0)
            return {"status": "ok", "action": "wda_key", "combo": low}
        if low in {"vol_up", "volumeup"}:
            await self._request(session, "POST", "/wda/pressButton", json_body={"name": "volumeUp"}, timeout_sec=5.0)
            return {"status": "ok", "action": "wda_key", "combo": low}
        if low in {"vol_down", "volumedown"}:
            await self._request(session, "POST", "/wda/pressButton", json_body={"name": "volumeDown"}, timeout_sec=5.0)
            return {"status": "ok", "action": "wda_key", "combo": low}
        raise WDAError(f"WDA 不支持按键：{low}")

    async def home(self, session: aiohttp.ClientSession) -> dict[str, Any]:
        await self._request(session, "POST", "/wda/homescreen", json_body={}, timeout_sec=6.0)
        return {"status": "ok", "action": "wda_home"}

    async def launch_app(self, session: aiohttp.ClientSession, app_name: str) -> dict[str, Any]:
        """按 Bundle ID 毫秒级直启 iOS App，完全不走 Spotlight！"""
        bundle_id = resolve_bundle_id(app_name)
        if not bundle_id:
            raise WDAError(f"未找到应用「{app_name}」对应的 Bundle ID")
        try:
            await self._session_request(
                session,
                "POST",
                "/wda/apps/activate",
                json_body={"bundleId": bundle_id},
                timeout_sec=10.0,
            )
        except WDAError:
            await self._session_request(
                session,
                "POST",
                "/wda/apps/launch",
                json_body={"bundleId": bundle_id},
                timeout_sec=12.0,
            )
        return {"status": "ok", "action": "wda_launch", "app": app_name, "bundle_id": bundle_id}
