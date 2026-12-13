#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
SmartDeskDisplay - XiaoZhi WebSocket AI Gateway
================================================
流式语音网关（兼容小智 WebSocket 协议）。
- ASR: 由 ASR_PROVIDER 配置（DeepSeek / 智谱）
- LLM: 通过 AI_PROVIDER / LLM_MODEL 配置
- TTS: 微软 EdgeTTS + miniaudio，向设备下发 16kHz 单声道 PCM
- 支持分段预取、主动打断、设备回执与手机视觉控制代理；实际延迟取决于网络与模型。
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import datetime
import hmac
import io
import json
import logging
import math
import os
import re
import socket
import struct
import sys
import time
import uuid
import wave

import aiohttp
import edge_tts
import miniaudio
from tts_engine import synthesize_pcm
import pypinyin
import websockets
from aiohttp import web

from persona_manager import (
    PERSONA_BY_ID,
    PERSONA_CONSOLE_HTML,
    VOICE_BY_ID,
    PersonaManager,
    resolve_persona_from_hint,
    resolve_voice_from_hint,
)
from providers.asr import transcribe_wav as provider_transcribe_wav
from providers.registry import (
    build_ssl_context,
    resolve_effective_asr,
    resolve_effective_llm,
    resolve_effective_tts,
)
from providers.tts import synthesize_pcm as provider_synthesize_pcm

def pop_tts_segment(buffer: str, *, first: bool = False) -> tuple[str, str]:
    """Start on a natural phrase boundary and keep short interjections with the next phrase."""
    for pause in re.finditer(r'[。！？!?；;\n，,：:、]', buffer[:72]):
        spoken = re.sub(r'[\W_]+', '', buffer[:pause.start()])
        minimum = (16 if first else 32) if pause.group() in '，,：:、' else 10
        if len(spoken) >= minimum:
            cut = pause.end()
            return buffer[:cut], buffer[cut:]
    if len(buffer) < 72:
        return "", buffer
    word_end = buffer.rfind(' ', 32, 72)
    cut = word_end + 1 if word_end >= 0 else 72
    return buffer[:cut], buffer[cut:]


def to_pinyin(text: str) -> str:
    if not text:
        return ""
    if text.isascii():
        return text.lower().strip()
    return ''.join(pypinyin.lazy_pinyin(text)).lower().strip()

def load_env_file():
    """自动加载 .env 环境变量文件"""
    for env_path in [".env", "../.env", os.path.join(os.path.dirname(__file__), ".env")]:
        if os.path.isfile(env_path):
            try:
                with open(env_path, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if line and not line.startswith("#") and "=" in line:
                            k, v = line.split("=", 1)
                            k, v = k.strip(), v.strip().strip("'\"")
                            if k not in os.environ:
                                os.environ[k] = v
            except Exception:
                pass
            break

load_env_file()

def is_hallucination_or_noise(text: str) -> bool:
    if not text:
        return True
    clean = re.sub(r'[\s\W_#。，？！]+', '', text)
    if not clean:
        return True

    lower = text.lower().strip()
    hallucination_patterns = [
        "sound of", "audio of", "noise of", "background noise",
        "typing", "keyboard", "person speaking", "person walking",
        "music playing", "laughter", "breathing", "cough", "whisper",
        "silence", "ambient", "snicker", "giggle", "footsteps",
        "chair squeak", "throat clearing", "muffled", "rustling",
        "clapping", "applause", "rain or snow", "electronic device",
        "thank you for watching", "thanks for watching", "please subscribe",
        "subtitles by", "amara.org", "translated by", "media provided by"
    ]
    if any(p in lower for p in hallucination_patterns):
        return True

    # 过滤括弧形式的提示音识别结果 [Music], (Applause) 等
    if re.fullmatch(r'[\[\(（【].*?[\]\)）】]', text.strip()):
        return True

    # 过滤连续无意义单字符 (如 ...... 或 aaaa)
    if len(set(clean)) <= 1 and len(clean) > 1:
        return True

    # 纯英文且极短的无意义单个小词过滤 (允许常用命令词)
    if text.isascii():
        words = lower.split()
        if len(words) == 1 and len(words[0]) <= 2:
            allowed_short = {"hi", "ok", "no", "go", "up", "on", "tv"}
            if words[0] not in allowed_short:
                return True

    return False

SYSTEM_APP_MAP = {
    "相册": "photos",
    "照片": "photos",
    "设置": "settings",
    "相机": "camera",
    "拍照": "camera",
    "备忘录": "notes",
    "备忘": "notes",
    "时钟": "clock",
    "闹钟": "clock",
    "计算器": "calculator",
    "天气": "weather",
    "日历": "calendar",
    "邮件": "mail",
    "电话": "phone",
    "短信": "messages",
    "信息": "messages",
    "地图": "gaode",
    "高德": "gaode",
    "高德地图": "gaode",
    "微信": "weixin",
    "网易云": "wangyiyun",
    "网易云音乐": "wangyiyun",
    "qq音乐": "qqmusic",
    "b站": "bilibili",
    "哔哩哔哩": "bilibili",
    "抖音": "douyin",
    "快手": "kuaishou",
    "小红书": "xiaohongshu",
    "淘宝": "taobao",
    "京东": "jingdong",
    "拼多多": "pinduoduo",
    "美团": "meituan",
    "饿了么": "eleme",
    "支付宝": "zhifubao",
    "剪映": "jianying",
    "知乎": "zhihu",
    "微博": "weibo",
    "滴滴": "didi",
    "夸克": "kuake"
}

# 配置日志输出
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
logging.getLogger("websockets").setLevel(logging.INFO)
logger = logging.getLogger("XiaoZhiGateway")

from model_config import ModelConfig
MODEL_CONFIG = ModelConfig()
LLM_MODEL = MODEL_CONFIG.llm
OCR_MODEL = MODEL_CONFIG.ocr
PORT = int(os.environ.get("PORT", "8000"))
HTTP_PORT = int(os.environ.get("HTTP_PORT", str(PORT + 1)))
PATH = "/xiaozhi/v1/"
BIND_HOST = os.environ.get("GATEWAY_BIND", "0.0.0.0")
GATEWAY_TOKEN = os.environ.get("GATEWAY_TOKEN", "").strip()
VOICE = os.environ.get("VOICE", "zh-CN-XiaoxiaoNeural")
DEFAULT_PERSONA = os.environ.get("DEFAULT_PERSONA", os.environ.get("PERSONA", "warm")).strip() or "warm"
PERSONA_MANAGER = PersonaManager(default_voice=VOICE, default_persona=DEFAULT_PERSONA)
VISION_URL = os.environ.get("VISION_URL", "http://127.0.0.1:8002")
MAX_AUDIO_BYTES = int(os.environ.get("MAX_AUDIO_BYTES", str(2 * 1024 * 1024)))
MAX_UTTERANCE_BYTES = int(os.environ.get("MAX_UTTERANCE_BYTES", str(512 * 1024)))
MAX_CONNECTIONS = int(os.environ.get("MAX_CONNECTIONS", "8"))
MAX_REQUESTS_PER_MINUTE = int(os.environ.get("MAX_REQUESTS_PER_MINUTE", "30"))
ACTIVE_CONNECTIONS = 0
ACTIVE_SESSIONS = {}
LOG_TRANSCRIPTS = os.environ.get("LOG_TRANSCRIPTS", "false").strip().lower() in {"1", "true", "yes", "on"}
PROCESS_STARTED_AT = time.time()
RUNTIME_STORE = None


def set_runtime_store(store) -> None:
    """Attach a live SQLite ConfigStore for hot-reloaded LLM/ASR/TTS/wake-words/schedules."""
    global RUNTIME_STORE
    RUNTIME_STORE = store
    if store is not None:
        PERSONA_MANAGER.set_custom_personas(store.list_custom_personas())


def get_runtime_llm_config() -> dict:
    if RUNTIME_STORE is not None:
        return resolve_effective_llm(RUNTIME_STORE.get_all_settings())
    return {
        "provider": MODEL_CONFIG.provider,
        "chat_url": MODEL_CONFIG.chat_url,
        "api_key": MODEL_CONFIG.key,
        "model": LLM_MODEL,
        "max_tokens": 256,
        "extra_options": MODEL_CONFIG.chat_options(LLM_MODEL),
    }


def get_runtime_asr_config() -> dict:
    if RUNTIME_STORE is not None:
        return resolve_effective_asr(RUNTIME_STORE.get_all_settings())
    return {
        "provider": MODEL_CONFIG.asr_provider,
        "url": MODEL_CONFIG.asr_url,
        "api_key": MODEL_CONFIG.asr_key,
        "model": "glm-asr-2512" if MODEL_CONFIG.asr_provider == "zhipu" else "",
    }


def get_runtime_tts_config() -> dict:
    if RUNTIME_STORE is not None:
        return resolve_effective_tts(RUNTIME_STORE.get_all_settings())
    return {
        "provider": "edge_tts",
        "api_key": os.environ.get("DEEPSEEK_API_KEY", "").strip(),
    }


def get_runtime_wake_words() -> list[str]:
    base = [
        "噜噜", "鲁鲁", "罗鲁", "露露", "璐璐", "撸撸", "路路", "陆陆",
        "lulu", "Lulu", "小智", "小助手", "嘿露", "嘿噜", "嘿鲁", "嗨露", "嗨噜",
    ]
    if RUNTIME_STORE is not None:
        custom = RUNTIME_STORE.get_section("assistant").get("wake_words") or []
        merged = [str(w).strip() for w in custom if str(w).strip()]
        if merged:
            # Always keep phonetic variants for 噜噜 when included
            if any("噜" in w for w in merged):
                for alias in ("鲁鲁", "露露", "璐璐", "撸撸", "路路", "lulu", "Lulu"):
                    if alias not in merged:
                        merged.append(alias)
            return merged
    return base


def get_runtime_vision_url() -> str:
    if RUNTIME_STORE is not None:
        return str(RUNTIME_STORE.get_section("plugins").get("vision_url") or VISION_URL).rstrip("/")
    return VISION_URL.rstrip("/")


def is_iphone_vision_enabled() -> bool:
    if RUNTIME_STORE is not None:
        return bool(RUNTIME_STORE.get_section("plugins").get("iphone_vision_enabled", False))
    return True


def get_runtime_gateway_token() -> str:
    if RUNTIME_STORE is not None:
        tok = RUNTIME_STORE.get_legacy_gateway_token().strip()
        if tok:
            return tok
    return GATEWAY_TOKEN


def is_pc_monitor_enabled() -> bool:
    if RUNTIME_STORE is not None:
        return bool(RUNTIME_STORE.get_section("plugins").get("pc_monitor_enabled", True))
    return True


def is_log_transcripts_enabled() -> bool:
    if RUNTIME_STORE is not None:
        return bool(RUNTIME_STORE.get_section("assistant").get("log_transcripts", False))
    return LOG_TRANSCRIPTS


def get_active_sessions():
    if isinstance(ACTIVE_SESSIONS, dict):
        return list(ACTIVE_SESSIONS.values())
    return list(ACTIVE_SESSIONS)


def private_text(text: str) -> str:
    if is_log_transcripts_enabled():
        return text
    return f"<redacted:{len(text)} chars>"


def validate_fields(body, fields: dict[str, type]) -> None:
    """JSON 边界不做隐式转换，尤其不能将 'false' 或 0 当作布尔值。"""
    if not isinstance(body, dict):
        raise ValueError("json object required")
    for key, expected in fields.items():
        if key in body and type(body[key]) is not expected:
            raise ValueError(f"invalid type for {key}")


def validate_tool_call(name: str, arguments: str) -> dict:
    definition = next((t["function"] for t in TOOLS_DEF if t["function"]["name"] == name), None)
    if definition is None:
        raise ValueError("unknown tool")
    args = json.loads(arguments or "{}")
    schema = definition["parameters"]
    types = {"string": str, "integer": int, "boolean": bool}
    properties = schema.get("properties", {})
    validate_fields(args, {key: types[prop["type"]] for key, prop in properties.items()})
    if set(args) - set(properties) or any(key not in args for key in schema.get("required", [])):
        raise ValueError("unknown or missing tool arguments")
    for key, value in args.items():
        prop = properties[key]
        if "enum" in prop and value not in prop["enum"]:
            raise ValueError(f"invalid value for {key}")
    if name == "set_volume" and not 0 <= args["volume"] <= 100:
        raise ValueError("volume must be 0-100")
    if name == "add_schedule":
        if not args["title"].strip():
            raise ValueError("title required")
        if len(normalize_schedule_title(args["title"], beijing_now()).encode("utf-8")) > 160:
            raise ValueError("schedule title exceeds 160 UTF-8 bytes")
    return args


def validate_persona_body(body):
    validate_fields(body, {"persona_id": str, "voice": str, "rate_pct": int,
                          "pitch_hz": int, "user_title": str, "custom_prompt": str,
                          "apply_preset_voice": bool, "text": str})
    if "voice" in body and not resolve_voice_from_hint(body["voice"]):
        raise ValueError("unsupported voice")
    if "persona_id" in body and not resolve_persona_from_hint(body["persona_id"]):
        raise ValueError("unsupported persona")


def validate_device_payload(body):
    validate_fields(body, {"action": str, "app": str, "query": str, "text": str,
                          "dx": int, "dy": int, "wheel": int, "button": int,
                          "duration_ms": int, "keycode": int, "modifier": int})
    allowed = set()
    for tool in TOOLS_DEF:
        if tool["function"]["name"] == "control_iphone":
            allowed.update(tool["function"]["parameters"]["properties"]["action"]["enum"])
    allowed.update({"status", "get_tasks", "type_text", "key_press", "bridge_trigger", "spotlight",
                    "mouse_move", "mouse_click", "mouse_double_click", "mouse_drag", "mouse_scroll",
                    "scroll_down", "scroll_up", "page_down", "page_up", "scroll_top", "scroll_bottom"})
    if body.get("action") not in allowed:
        raise ValueError("unsupported action")
    for key, low, high in (("dx", -4096, 4096), ("dy", -4096, 4096), ("wheel", -127, 127),
                           ("button", 1, 7), ("duration_ms", 50, 2000), ("keycode", 0, 255), ("modifier", 0, 255)):
        if key in body and not low <= body[key] <= high:
            raise ValueError(f"invalid range for {key}")
    for action, key in (("open_app", "app"), ("search_content", "query"), ("type_text", "text")):
        if body["action"] == action:
            value = body.get(key, "")
            if not value or len(value.encode("utf-8")) > 64 or any(ord(c) > 126 or (ord(c) < 32 and c not in "\t\r\n") for c in value):
                raise ValueError(f"{key} must contain 1-64 ASCII bytes")
    if body["action"] == "key_press" and "keycode" not in body:
        raise ValueError("keycode required")


def speech_is_busy(session):
    active = getattr(session, "active_task", None)
    lock = getattr(session, "speech_lock", None)
    return bool((active and not active.done()) or (lock and lock.locked()))


async def play_external_speech(targets, text, override=None):
    # 同一事件循环中先拿完所有锁再开始播报，防止两个 HTTP 请求交错推送 PCM。
    async with contextlib.AsyncExitStack() as stack:
        for target in targets:
            if not hasattr(target, "speech_lock"):
                target.speech_lock = asyncio.Lock()
            await stack.enter_async_context(target.speech_lock)
        for target in targets:
            target.is_aborted = False
        jobs = [asyncio.create_task(s.handle_tts_sentence(text) if override is None else
                                    s.handle_tts_sentence(text, tts_override=override)) for s in targets]
        success = False
        try:
            results = await asyncio.gather(*jobs, return_exceptions=True)
            success = all(result is not False and not isinstance(result, BaseException) for result in results)
            await asyncio.sleep(0.8)
        finally:
            for job in jobs:
                if not job.done():
                    job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            stopped = await asyncio.gather(*(s.send_json({"type": "tts", "state": "stop"}) for s in targets), return_exceptions=True)
        return success and all(not isinstance(result, BaseException) for result in stopped)

# XiaoZhi 原生标准设备控制工具集 (Function Calling / IoT 注册)
TOOLS_DEF = [
    {
        "type": "function",
        "function": {
            "name": "add_schedule",
            "description": "为桌面看板添加一条新的待办事项或排班日程。单次日程必须在title最前面包含标准日期前缀如'11/04 白班'、'11/05 08:00查房'，基于当前系统日期推算目标日期；若为每日重复日程则使用'每天 '前缀，如'每天 白天健身'",
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "带MM/DD日期前缀或'每天 '前缀的日程内容，例如：11/04 白班、11/05 查房、每天 白天健身"}
                },
                "required": ["title"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "query_schedule",
            "description": "查询桌面看板上记录的排班与待办日程。当主人询问'今天什么班'、'明天什么班'、'我哪天值班'、'有哪些日程'或查询特定日期的排班时调用",
            "parameters": {
                "type": "object",
                "properties": {
                    "date_desc": {
                        "type": "string",
                        "description": "要查询的时间范围，例如：今天、明天、后天、周五、全部、指定日期如11/04"
                    }
                }
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_volume",
            "description": "仅调节桌面智能屏(ESP32设备本身)的扬声器音量大小 (0-100)。严禁用于手机音量调节，手机音量必须使用 control_iphone(vol_up/vol_down/mute)",
            "parameters": {
                "type": "object",
                "properties": {
                    "volume": {"type": "integer", "description": "目标音量数值，0为静音，100为最大音量，推荐45"}
                },
                "required": ["volume"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "switch_view",
            "description": "控制桌面屏幕切换显示界面：全月排班日历大屏(calendar)、极简时钟看板(clock) 或 电脑硬件性能副屏(pc_monitor)",
            "parameters": {
                "type": "object",
                "properties": {
                    "view": {"type": "string", "enum": ["calendar", "clock", "pc_monitor"], "description": "目标界面名称：calendar(排班日历), clock(极简时钟), pc_monitor(电脑硬件性能监控)"}
                },
                "required": ["view"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "clear_schedule",
            "description": "清空桌面看板上的所有待办事项与排班日程",
            "parameters": {
                "type": "object",
                "properties": {}
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "control_iphone",
            "description": "仅用于通过蓝牙 HID 执行 iOS 系统级快捷键和媒体操作：单纯打开某个 App（无 App 内部操作）、系统全局搜索、媒体播放/切歌、刷上下视频、手机音量、截屏、锁屏、Siri、返回主屏和多任务。凡是需要在 App 内部执行的深度操作（如微信给某人发/回消息、美团/饿了么点外卖或选菜、App 内搜索、点击页面按钮等）一律禁止调用本工具，必须直接调用 control_iphone_vision。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": [
                            "open_app",
                            "search_content",
                            "next_video",
                            "prev_video",
                            "pause",
                            "next_track",
                            "prev_track",
                            "vol_up",
                            "vol_down",
                            "mute",
                            "screenshot",
                            "lock_screen",
                            "siri",
                            "home",
                            "app_switcher"
                        ],
                        "description": "动作类型：open_app(仅单纯打开应用), search_content(iOS Spotlight全局搜索), next_video(下一个短视频), prev_video(上一个短视频), pause(播放暂停), next_track(下一首), prev_track(上一首), vol_up(手机音量调大), vol_down(手机音量调小), mute(手机静音), screenshot(截屏), lock_screen(锁屏), siri(呼出Siri), home(返回主屏幕/返回桌面), app_switcher(多任务切换)"
                    },
                    "app": {
                        "type": "string",
                        "description": "要打开的应用名称（仅在单纯打开 App 且无后续 App 内操作时使用）"
                    },
                    "query": {
                        "type": "string",
                        "description": "Spotlight 全局搜索关键词，仅在 action=search_content 时使用"
                    }
                },
                "required": ["action"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "control_iphone_vision",
            "description": "多模态视觉深度操控 iPhone：自动打开目标 App、识别屏幕元素并执行多步点击/滑动/中文输入。适用于所有 App 内部深度任务，例如：打开微信给某人发消息或回消息、在美团或饿了么点外卖/点奶茶/选店铺加购、在高德/抖音/小红书/淘宝/微信内部搜索和点击、查看页面内容。请直接把用户的完整目标一次性传入 goal，不要先调用 control_iphone(open_app)。涉及发送微信消息、提交订单付款、转账、删除等敏感动作时，首次调用 confirmed 必须为 false，视觉 Agent 会在最后一步前暂停等待确认。",
            "parameters": {
                "type": "object",
                "properties": {
                    "goal": {
                        "type": "string",
                        "description": "完整且保留全部细节的手机操作目标，例如：打开微信给张三发消息说明天早上九点开会；在美团点一份瑞幸生椰拿铁外卖；打开高德地图搜索香格里拉并查看路线"
                    },
                    "confirmed": {
                        "type": "boolean",
                        "description": "仅当主人在本轮明确确认发送/下单/支付/删除等敏感操作时为 true；首次请求和普通查询必须为 false"
                    }
                },
                "required": ["goal"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "set_persona",
            "description": "切换桌面助手的语音音色、语速、音调或角色性格预设。当用户要求换声音/换音色（如男声、女声、甜美少女、播音腔、东北话、陕西话、台湾腔、粤语）、调节语速或音调、切换聊天性格（温柔贴心/元气活力/傲娇护短/毒舌损友/高冷管家/儒雅暖男/软萌治愈），或修改对用户的称呼时调用。",
            "parameters": {
                "type": "object",
                "properties": {
                    "persona": {
                        "type": "string",
                        "description": "目标性格预设 ID 或中文名：warm(温柔贴心)、lively(元气活力)、tsundere(傲娇护短)、sharp(毒舌损友)、calm(高冷管家)、gentleman(儒雅暖男)、soft_tw(软萌治愈)、custom(自定义)"
                    },
                    "voice": {
                        "type": "string",
                        "description": "目标音色 ID 或中文描述，如：男声、女声、甜美少女、成熟男声、播音男声、台湾腔、东北话、陕西话、粤语、晓晓、晓伊、云希、云健、云扬、晓北、晓曼、艾娃、艾玛、安德鲁、布莱恩、星澜 Stella、潮汐 Tide 等；DeepSeek 音色使用固定语速音调"
                    },
                    "rate_pct": {
                        "type": "integer",
                        "description": "语速百分比偏移，范围 -30 到 40，默认 10（负数为变慢，正数为变快）"
                    },
                    "pitch_hz": {
                        "type": "integer",
                        "description": "音调偏移，范围 -12 到 12，默认 0"
                    },
                    "user_title": {
                        "type": "string",
                        "description": "对用户的称呼，例如 主人、老板、昵称"
                    },
                    "custom_prompt": {
                        "type": "string",
                        "description": "用户口头补充的角色设定要求"
                    },
                    "apply_preset_voice": {
                        "type": "boolean",
                        "description": "仅切换性格且用户未指定音色时，是否同步切换该性格的推荐音色（默认 true）"
                    }
                }
            }
        }
    }
]

def get_local_ip():
    """获取本机局域网 IP"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(('8.8.8.8', 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return '127.0.0.1'

def pcm_to_wav(pcm_data: bytes, sample_rate: int = 16000, channels: int = 1, sampwidth: int = 2) -> bytes:
    """将 PCM 裸数据包装为标准 WAV 容器格式"""
    buf = io.BytesIO()
    with wave.open(buf, 'wb') as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_data)
    return buf.getvalue()


def get_bearer_token(headers) -> str:
    """从请求头提取 Bearer 令牌，不把令牌放进 URL 或日志。"""
    value = ""
    if headers:
        try:
            value = headers.get("Authorization", "") or ""
        except AttributeError:
            value = ""
    if not value.startswith("Bearer "):
        return ""
    return value[7:].strip()


def token_is_valid(token: str) -> bool:
    return bool(GATEWAY_TOKEN and token and hmac.compare_digest(token.encode("utf-8"), GATEWAY_TOKEN.encode("utf-8")))


def websocket_is_authorized(ws) -> bool:
    request = getattr(ws, "request", None)
    headers = getattr(request, "headers", None)
    return token_is_valid(get_bearer_token(headers))


_PROVIDER_SESSION = None

async def get_provider_session() -> aiohttp.ClientSession:
    global _PROVIDER_SESSION
    if _PROVIDER_SESSION is None or _PROVIDER_SESSION.closed:
        ssl_ctx = build_ssl_context()
        connector = aiohttp.TCPConnector(limit=16, ttl_dns_cache=300, keepalive_timeout=60.0, ssl=ssl_ctx)
        _PROVIDER_SESSION = aiohttp.ClientSession(connector=connector)
    return _PROVIDER_SESSION

async def transcribe_audio(wav_bytes: bytes) -> str:
    """使用配置的 ASR 服务将语音快速识别为文字"""
    if RUNTIME_STORE is not None:
        session = await get_provider_session()
        return await provider_transcribe_wav(wav_bytes, get_runtime_asr_config(), session=session)

    url = MODEL_CONFIG.asr_url
    headers = {"Authorization": f"Bearer {MODEL_CONFIG.asr_key}"}
    
    data = aiohttp.FormData()
    if MODEL_CONFIG.asr_provider == "zhipu":
        data.add_field("model", "glm-asr-2512")
    data.add_field("file", wav_bytes, filename="audio.wav", content_type="audio/wav")
    
    t0 = time.time()
    try:
        session = await get_provider_session()
        async with session.post(url, headers=headers, data=data, timeout=aiohttp.ClientTimeout(total=6.0)) as resp:
            if resp.status == 200:
                res_json = await resp.json()
                text = res_json.get("text", "").strip()
                logger.info(f"[ASR] 识别耗时 {time.time()-t0:.2f}s -> 内容: 「{private_text(text)}」")
                return text
            else:
                err_txt = await resp.text()
                logger.error(f"[ASR] 识别失败 HTTP {resp.status}: {err_txt}")
                return ""
    except Exception as e:
        logger.error(f"[ASR] 异常: {e}")
        return ""

def beijing_now():
    return datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))


def resolve_schedule_date(text: str, now: datetime.datetime):
    for word, days in (("大后天", 3), ("后天", 2), ("明天", 1), ("今天", 0)):
        if word in text:
            return now + datetime.timedelta(days=days), word
    week = re.search(r"(?P<prefix>下|本|这)?(?:周|星期)(?:周)?(?P<day>[一二三四五六日天])", text)
    if week:
        day = "一二三四五六日".find(week["day"].replace("天", "日"))
        delta = day - now.weekday()
        if week["prefix"] == "下":
            delta += 7
        elif not week["prefix"]:
            delta %= 7
        return now + datetime.timedelta(days=delta), week.group()
    explicit = re.search(r"(?<!\d)(\d{1,2})[/\-.月](\d{1,2})(?:日)?(?!\d)", text)
    if explicit:
        try:
            return now.replace(month=int(explicit[1]), day=int(explicit[2])), explicit.group()
        except ValueError:
            return None
    return None


def normalize_schedule_title(title: str, now_dt: datetime.datetime) -> str:
    title = title.strip()
    if not title:
        return title
    if "每天" in title or "每日" in title:
        body = re.sub(r'^(?:每天|每日)\s*', '', title.replace("每日", "每天")).strip()
        return f"每天 {body}" if body and not title.startswith("每天 ") else title
    if re.search(r'\d{1,2}[/\-\.]\d{1,2}', title) or re.search(r'\d{1,2}月\d{1,2}', title):
        return title

    resolved = resolve_schedule_date(title, now_dt)
    if resolved:
        date, word = resolved
        body = title.replace(word, "", 1).strip()
        return f"{date:%m/%d} {body}"
    return title


def get_system_telemetry():
    """采集真实指标；缺少采集库或权限时明确标记不可用。"""
    stats = {"type": "pc_stats", "available": False,
             "cpu": None, "mem": None, "net_down": None, "net_up": None, "temp": None}
    try:
        import psutil
        stats["cpu"] = int(psutil.cpu_percent(interval=None))
        stats["mem"] = int(psutil.virtual_memory().percent)
        current = psutil.net_io_counters()
        now = time.monotonic()
        previous = getattr(get_system_telemetry, "_last_sample", None)
        if previous:
            last, stamp = previous
            elapsed = max(.001, now - stamp)
            stats["net_down"] = max(0, int((current.bytes_recv - last.bytes_recv) / 1024 / elapsed))
            stats["net_up"] = max(0, int((current.bytes_sent - last.bytes_sent) / 1024 / elapsed))
        get_system_telemetry._last_sample = (current, now)
        stats["available"] = True
    except Exception as exc:
        logger.debug("[TELEMETRY] 采集不可用: %s", exc)
    return stats

ACTION_KEYWORDS = (
    "日程", "排班", "提醒", "开会", "记一", "添加", "记录", "备忘", "值班", "查房", "手术", "门诊",
    "上班", "下班", "休假", "放假", "轮休", "休息", "有空", "安排",
    "音量", "大声", "小声", "静音", "声音", "吵",
    "日历", "时钟", "看板", "切屏", "切换", "全月",
    "电脑监控", "副屏", "硬件", "性能", "CPU", "cpu", "内存", "网速", "监控",
    "清空", "清除", "删除",
    "打开", "启动", "运行", "开一下", "开启", "进入", "切到",
    "搜索", "搜一下", "搜", "查一下", "找一下", "找找", "搜搜", "查",
    "导航", "带我去", "怎么走", "路线", "去哪",
    "下一个", "上一条", "上一个", "下一首", "上一首", "切歌", "放歌",
    "下滑", "上滑", "翻页", "下一页", "上一页", "滚动",
    "暂停", "播放", "继续", "停止",
    "手机", "iPhone", "桌面", "主屏幕", "主页", "退出", "后台", "多任务",
    "截屏", "截图", "拍屏", "锁屏", "关屏", "熄屏", "休眠",
    "Siri", "siri", "语音助手",
    "回消息", "回复消息", "发消息", "发微信", "发个", "发条", "发给", "回复", "回个",
    "确认", "确定", "确认发送", "确定发送", "发吧", "发送", "取消", "算了",
    "外卖", "点外卖", "叫外卖", "点餐", "叫餐", "点个", "点一份", "点杯", "下单", "买",
    "加购", "购物车", "结算", "付款", "支付", "打车", "叫车", "订酒店", "买票", "挂号",
    "点击", "点一下", "按一下", "返回", "帮我", "给", "看看", "刷",
    "抖音", "高德", "地图", "微信", "小红书", "快手", "淘宝", "京东",
    "美团", "拼多多", "网易云", "QQ音乐", "B站", "哔哩哔哩", "相机",
    "拍照", "设置", "计算器", "备忘录", "相册", "照片", "剪映", "知乎",
    "微博", "饿了么", "夸克", "飞书", "钉钉", "滴滴", "支付宝", "瑞幸", "星巴克", "霸王茶姬",
    "音色", "换声", "男声", "女声", "少年音", "少女音", "播音", "东北话", "台湾腔", "台妹", "粤语", "广东话", "陕西话",
    "艾娃", "艾玛", "安德鲁", "布莱恩", "晓曼",
    "语速", "音调", "说慢", "说快", "慢一点", "快一点",
    "性格", "人设", "角色", "温柔", "活泼", "元气", "傲娇", "毒舌", "损友", "高冷", "管家", "暖男", "软萌", "叫我", "称呼",
)


def is_confirmation_utterance(text: str) -> bool:
    norm = re.sub(r"[\s，。！？、,.!?~～嗯啊哦吧呀呢]+", "", text or "").lower()
    if not norm or len(norm) > 16:
        return False
    if is_cancellation_utterance(text):
        return False
    exact_ok = {
        "确认", "确定", "确认发送", "确定发送", "确认下单", "确定下单", "确认提交",
        "确定提交", "确认支付", "确定支付", "确认继续", "确定继续", "继续",
        "发送", "发", "好", "好的", "可以", "行", "是的", "对", "对的", "同意", "没问题",
        "yes", "ok", "confirm",
    }
    if norm in exact_ok:
        return True
    return bool(re.fullmatch(
        r"(?:好的?|可以|行)?(?:确认发送|确定发送|确认下单|确定下单|确认执行|确定执行|确认继续|确定继续|发出去|直接发|发吧|发|发送|继续)",
        norm,
    ))


def is_cancellation_utterance(text: str) -> bool:
    norm = re.sub(r"[\s，。！？、,.!?~～]+", "", text or "").lower()
    if not norm or len(norm) > 16:
        return False
    return any(
        k in norm
        for k in ("取消", "算了", "不要", "不用", "别发", "不发", "别点", "别下", "不买", "放弃", "停止", "cancel", "stop")
    )


def has_action_intent_for_query(query: str, has_pending_vision: bool = False) -> bool:
    if has_pending_vision or is_deep_phone_goal(query):
        return True
    q = query or ""
    return any(kw in q for kw in ACTION_KEYWORDS)


def is_deep_phone_goal(query: str) -> bool:
    """判断用户语音是否是必须在 App 内部执行多步操作的深度任务（不应只做简单的蓝牙 open_app）。"""
    q = (query or "").strip()
    if not q:
        return False
    deep_markers = (
        "发消息", "回消息", "回复", "发微信", "发条", "发个", "发给",
        "外卖", "点餐", "叫餐", "订餐", "定餐", "点单", "拼单",
        "点一份", "点个", "点杯", "点碗", "点份", "订一份", "定一份", "订个", "定个",
        "帮我点", "给我点", "替我点", "帮我订", "帮我定",
        "下单", "加购", "购物车", "结算", "买",
        "奶茶", "咖啡", "夜宵", "吃的", "喝的",
        "搜索", "搜一下", "搜搜", "查找", "找一下", "查一下", "导航", "路线", "打车", "叫车",
        "点击", "点一下", "点赞", "评论", "收藏", "关注", "转发", "朋友圈",
    )
    if any(m in q for m in deep_markers):
        return True
    # 带应用内动作的口语指令不能降级为一次 Spotlight 启动。
    if re.search(r"(?:打开|进入|启动|微信|抖音|小红书|淘宝|支付宝|高德|哔哩哔哩|美团)"
                 r".*?(?:然后|接着|再帮我|看看|看一下|查看|读一下|搜|查|找|切到|播放|选中|输入|点开|进入|回复)", q):
        return True
    if re.search(r"(?:点|订|定|买|来)(?:一|两|三|几|\d)?(?:份|个|杯|碗|盒|桶|串|斤|张)", q):
        return True
    if re.search(r"(?:美团|饿了么).*(?:点|订|定|买|吃|喝|选|挑|搜|找|查|来)", q):
        return True
    if re.search(r"给.{1,20}(?:发|回|说|转|点|买)", q):
        return True
    return False


def phone_reply(result: dict) -> str:
    """只播报控制器回执，不让聊天模型重新判断是否成功或改写确认问题。"""
    status = result.get("status")
    if status == "needs_confirmation":
        return result.get("question") or result.get("summary") or "手机操作需要确认，请核对手机画面。"
    if status == "ok":
        return result.get("summary") or result.get("message") or "操作已结束，请核对手机画面。"
    return result.get("message") or "手机操作未完成，请检查当前页面。"


class ClientSession:
    def __init__(self, ws, device_id: str = "", device_name: str = ""):
        self.ws = ws
        self.session_id = str(uuid.uuid4().hex[:12])
        self.device_id = device_id or self.session_id
        self.device_name = device_name or "桌面智能屏"
        self.firmware_version = ""
        self.board = ""
        self.device_telemetry: dict = {}
        self.connected_at = time.time()
        raw_ip = ws.remote_address[0] if (hasattr(ws, 'remote_address') and ws.remote_address) else ""
        self.device_ip = raw_ip or "127.0.0.1"
        self.audio_buffer = bytearray()
        self.active_task = None
        self.telemetry_task = None
        self.chat_history = []
        self.speech_lock = asyncio.Lock()
        self.last_query_time = 0.0
        self.is_aborted = False
        self.request_times = collections.deque()
        self.device_requests = {}
        self.pending_vision_goal = ""
        self.pending_vision_token = ""
        self.pending_vision_question = ""
        self.pending_vision_at = 0.0

    def remember_turn(self, query: str, reply: str):
        self.last_query_time = time.time()
        self.chat_history.extend([{"role": "user", "content": query}, {"role": "assistant", "content": reply}])
        del self.chat_history[:-12]

    async def stop_active_task(self):
        task = self.active_task
        if task:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.active_task = None

    async def start_active_task(self, factory):
        # 旧任务清理结束后才重置 is_aborted，避免两个流水线交叉推送音频。
        self.is_aborted = True
        await self.stop_active_task()
        async with self.speech_lock:
            self.active_task = asyncio.create_task(factory())

    def has_pending_vision(self, now_ts: float | None = None) -> bool:
        if not self.pending_vision_goal:
            return False
        now = time.time() if now_ts is None else now_ts
        if now - self.pending_vision_at > 180.0:
            self.clear_pending_vision()
            return False
        return True

    def set_pending_vision(self, goal: str, confirm_token: str = "", question: str = ""):
        self.pending_vision_goal = (goal or "").strip()
        self.pending_vision_token = (confirm_token or "").strip()
        self.pending_vision_question = (question or "").strip()
        self.pending_vision_at = time.time()

    def clear_pending_vision(self):
        self.pending_vision_goal = ""
        self.pending_vision_token = ""
        self.pending_vision_question = ""
        self.pending_vision_at = 0.0

    async def request_device_action(self, payload: dict, timeout: float = 12.0):
        """Send a HID action over the live device WebSocket and await its ACK."""
        request_id = uuid.uuid4().hex
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self.device_requests[request_id] = future
        message = dict(payload)
        message.update({"type": "iot", "command": "iphone_action", "request_id": request_id})
        try:
            await self.send_json(message)
            return await asyncio.wait_for(future, timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError("device WebSocket did not acknowledge the action") from exc
        finally:
            self.device_requests.pop(request_id, None)

    def complete_device_request(self, data: dict) -> bool:
        request_id = str(data.get("request_id", ""))
        future = self.device_requests.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(data)
        return True

    def allow_request(self) -> bool:
        now_ts = time.time()
        while self.request_times and now_ts - self.request_times[0] > 60.0:
            self.request_times.popleft()
        if len(self.request_times) >= MAX_REQUESTS_PER_MINUTE:
            logger.warning(f"[SESSION {self.session_id}] 请求频率超过限制")
            return False
        self.request_times.append(now_ts)
        return True

    async def telemetry_loop(self):
        """定期向设备推送 PC 硬件监控数据 (每 2 秒一次，空闲时持续推送)"""
        try:
            while True:
                await asyncio.sleep(2.0)
                if not is_pc_monitor_enabled():
                    continue
                if self.is_aborted or (self.active_task and not self.active_task.done()):
                    continue
                stats = get_system_telemetry()
                await self.send_json(stats)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            logger.debug(f"[TELEMETRY ERROR] {e}")

    async def fetch_device_tasks(self):
        # 若服务端 SQLite 已托管日程，优先直接读取服务端真源（零延迟）
        if RUNTIME_STORE is not None:
            server_tasks = RUNTIME_STORE.list_schedules()
            if server_tasks:
                return server_tasks
        # 兼容旧版：通过既有 WebSocket 拉取，避免路由器/AP 拦截反向 HTTP 入站连接
        try:
            res = await self.request_device_action({"action": "get_tasks"}, timeout=3.0)
            if isinstance(res, dict) and isinstance(res.get("tasks"), list):
                return res["tasks"]
        except Exception as e:
            logger.debug(f"[FETCH TASKS WS] {e}")

        try:
            timeout = aiohttp.ClientTimeout(total=1.0)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                headers = {"Authorization": f"Bearer {get_runtime_gateway_token()}"}
                async with session.get(
                    f"http://{self.device_ip}/api/tasks",
                    headers=headers,
                ) as resp:
                    if resp.status == 200:
                        return await resp.json()
        except Exception as e:
            logger.debug(f"[FETCH TASKS HTTP] {e}")
        return None

    async def execute_iphone_vision_goal(self, goal: str, confirmed: bool = False, confirm_token: str = ""):
        """调用本机视觉控制器；执行期间定期向 ESP32 发送思考态保活，防止设备端思考超时。"""
        if RUNTIME_STORE is not None and not is_iphone_vision_enabled():
            return {
                "status": "error",
                "message": "iPhone 视觉操控插件未启用。请先在控制台「插件与系统」勾选启用。",
            }
        timeout = aiohttp.ClientTimeout(total=125.0, connect=3.0, sock_read=120.0)
        headers = {"Authorization": f"Bearer {get_runtime_gateway_token()}"}
        payload = {"goal": goal, "confirmed": bool(confirmed)}
        if confirm_token:
            payload["confirm_token"] = confirm_token

        keepalive_stop = asyncio.Event()

        async def keepalive_loop():
            try:
                await self.send_json({
                    "session_id": self.session_id,
                    "type": "llm",
                    "emotion": "thinking",
                    "text": "📱",
                    "status_text": "正在操控手机...",
                })
                started = time.monotonic()
                while not keepalive_stop.is_set() and not self.is_aborted:
                    try:
                        await asyncio.wait_for(keepalive_stop.wait(), timeout=4.5)
                    except asyncio.TimeoutError:
                        if not self.is_aborted:
                            await self.send_json({
                                "session_id": self.session_id,
                                "type": "llm",
                                "emotion": "thinking",
                                "text": "📱",
                                "status_text": f"操作手机中  {int(time.monotonic() - started)}秒",
                            })
            except asyncio.CancelledError:
                pass
            except Exception as exc:
                logger.debug(f"[VISION KEEPALIVE] {exc}")

        keepalive_task = asyncio.create_task(keepalive_loop())
        try:
            vision_base = get_runtime_vision_url()
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{vision_base}/api/iphone/control",
                    json=payload,
                    headers=headers,
                ) as response:
                    body = await response.text()
                    try:
                        result = json.loads(body)
                    except json.JSONDecodeError:
                        result = {"status": "error", "message": body[:300]}
                    if not isinstance(result, dict):
                        result = {"status": "error", "message": "手机控制服务返回格式无效"}
                    if response.status >= 400 and result.get("status") == "ok":
                        result = {"status": "error", "message": f"手机控制服务 HTTP {response.status}"}
                    if response.status >= 500:
                        logger.error(f"[VISION] HTTP {response.status}: {private_text(body)}")
                    logger.info("[VISION] http=%d status=%s elapsed_ms=%s steps=%d",
                                response.status, result.get("status"), result.get("elapsed_ms"),
                                len(result.get("steps") or []))
                    return result
        except asyncio.TimeoutError:
            return {"status": "error", "message": "手机视觉操作超时（步骤较多，请检查手机当前页面）"}
        except Exception as exc:
            logger.warning(f"[VISION] 控制器不可用: {exc}")
            return {
                "status": "error",
                "message": "手机视觉控制器未启动。请先在 Mac 运行 server/vision_controller.py",
            }
        finally:
            keepalive_stop.set()
            keepalive_task.cancel()
            await asyncio.gather(keepalive_task, return_exceptions=True)

    def filter_tasks_by_date(self, tasks, date_desc, now_dt):
        if not isinstance(tasks, list):
            return "暂时无法读取设备排班，请检查连接后重试"
        tasks = [t for t in tasks if isinstance(t, dict) and isinstance(t.get("text"), str) and not t.get("done")]
        if not tasks:
            return "暂无排班数据"
        resolved = resolve_schedule_date(date_desc, now_dt)
        if resolved:
            target_date, _ = resolved
            matches = []
            for task in tasks:
                text = task["text"]
                explicit = re.match(r"^(\d{1,2})[/\-.月](\d{1,2})(?:日)?(?=\D|$)", text)
                recurring = text.startswith(("每天", "每日"))
                if recurring or (explicit and (int(explicit[1]), int(explicit[2])) == (target_date.month, target_date.day)):
                    matches.append(text)
            prefix = f"目标日期({target_date:%m/%d})"
            return prefix + ("安排: " + "；".join(matches) if matches else "没有排班安排")
        return "近期排班安排: " + "；".join(t["text"] for t in tasks[:6])

    async def send_json(self, data: dict):
        try:
            msg = json.dumps(data, ensure_ascii=False)
            await self.ws.send(msg)
        except Exception as e:
            logger.error(f"[WS SEND JSON ERROR] {e}")
            raise ConnectionError("device websocket unavailable") from e

    async def send_binary(self, pcm_chunk: bytes):
        try:
            await asyncio.wait_for(self.ws.send(pcm_chunk), timeout=3.0)
        except asyncio.TimeoutError as exc:
            logger.warning("[WS AUDIO] 设备未及时接收音频，重建连接")
            with contextlib.suppress(Exception):
                await asyncio.wait_for(self.ws.close(code=1011, reason="Audio send timed out"), timeout=2.0)
            raise ConnectionError("device audio send timed out") from exc
        except Exception as e:
            logger.error(f"[WS SEND BINARY ERROR] {e}")
            raise ConnectionError("device websocket unavailable") from e

    async def handle_abort(self):
        """处理设备端主动打断 (Barge-in)"""
        logger.info(f"[SESSION {self.session_id}] 收到设备端打断 (Abort)！立即中止正在进行的生成与播报。")
        self.is_aborted = True
        await self.stop_active_task()
        self.audio_buffer.clear()

    async def process_user_audio(self, pcm_bytes: bytes | None = None):
        """处理用户完整语音帧：去直流 + AGC -> ASR -> LLM 流式 -> TTS 流式 -> 下发音频"""
        self.is_aborted = False
        if pcm_bytes is None:
            pcm_bytes = bytes(self.audio_buffer)
            self.audio_buffer.clear()
        
        if len(pcm_bytes) < 3200:  # 小于 0.1 秒的杂音忽略
            logger.info("[SESSION] 音频过短 (%d 字节)，静默忽略", len(pcm_bytes))
            await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
            return
        if len(pcm_bytes) > MAX_UTTERANCE_BYTES:
            logger.warning(f"[SESSION] 单次语音过长: {len(pcm_bytes)} 字节")
            await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
            return

        # 服务端纵深防御：先去除任何残留直流偏置，再做有效人声 RMS 检测与自适应增益 (AGC)
        try:
            sample_count = len(pcm_bytes) // 2
            samples = struct.unpack(f'<{sample_count}h', pcm_bytes)
            if samples:
                dc_mean = sum(samples) / sample_count
                if abs(dc_mean) > 8.0:
                    centered = [min(32767, max(-32768, int(round(s - dc_mean)))) for s in samples]
                else:
                    centered = samples
                max_amp = max(abs(s) for s in centered)
                rms = math.sqrt(sum(s * s for s in centered) / sample_count)
                logger.info("[AUDIO INPUT] 对话录音 %.2fs，RMS %.1f，峰值 %d (原直流均值 %.1f)",
                            sample_count / 16000, rms, max_amp, dc_mean)
                if rms < 10.0 and max_amp < 60:
                    logger.info("[AUDIO INPUT] 去直流后近似纯静音，忽略本次录音")
                    await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
                    return
                if 30 < max_amp < 15000:
                    gain = min(6.0, 20000.0 / max_amp)
                    pcm_bytes = bytes(struct.pack(
                        f'<{sample_count}h',
                        *[min(32767, max(-32768, int(s * gain))) for s in centered]
                    ))
                    logger.info(f"[AUDIO AGC] 动态增益激活: 原峰值 {max_amp} -> 提升 {gain:.2f}x")
                elif abs(dc_mean) > 8.0:
                    pcm_bytes = bytes(struct.pack(f'<{sample_count}h', *centered))
        except Exception as agc_err:
            logger.warning(f"[AUDIO AGC] 处理异常: {agc_err}")

        # 1. ASR 语音识别
        wav_data = pcm_to_wav(pcm_bytes, sample_rate=16000)
        query = await transcribe_audio(wav_data)
        
        if self.is_aborted:
            return
            
        if is_hallucination_or_noise(query):
            logger.info(f"[ASR] 过滤杂音/幻觉转写: 「{private_text(query)}」")
            await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
            return

        await self.process_user_query(query)

    async def process_user_query(self, query: str):
        """处理用户文本提问：LLM 流式 -> EdgeTTS 流式 -> 下发音频"""
        self.is_aborted = False

        # 会话超时保护：如果两次提问间隔超过 45 秒且没有待确认的手机视觉任务，清空陈旧上下文
        now_ts = time.time()
        pending_vision_active = self.has_pending_vision(now_ts)
        if not pending_vision_active and self.last_query_time > 0 and (now_ts - self.last_query_time > 45.0):
            logger.info(f"[SESSION {self.session_id}] 对话间隔超过 45s，自动开启全新对话轮次。")
            self.chat_history.clear()
        self.last_query_time = now_ts

        # 下发 STT 识别结果，让设备屏幕显示
        await self.send_json({
            "session_id": self.session_id,
            "type": "stt",
            "text": query
        })

        # 下发 表情为思考
        await self.send_json({
            "session_id": self.session_id,
            "type": "llm",
            "emotion": "thinking",
            "text": "🤔"
        })

        # 若存在待确认的敏感手机操作（如微信发送消息、外卖下单支付），优先确定性处理确认/取消，避免模型丢失上下文
        if pending_vision_active:
            if is_cancellation_utterance(query):
                self.clear_pending_vision()
                cancel_reply = "好的，已取消刚才的手机操作。"
                await self.handle_tts_sentence(cancel_reply)
                await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
                self.remember_turn(query, cancel_reply)
                return
            if is_confirmation_utterance(query):
                saved_goal = self.pending_vision_goal
                saved_token = self.pending_vision_token
                self.clear_pending_vision()
                logger.info(f"[VISION CONFIRM] 收到用户确认，续跑待执行目标: {private_text(saved_goal)}")
                confirm_res = await self.execute_iphone_vision_goal(
                    saved_goal,
                    confirmed=True,
                    confirm_token=saved_token,
                )
                if confirm_res.get("status") == "needs_confirmation":
                    self.set_pending_vision(
                        confirm_res.get("goal") or saved_goal,
                        confirm_res.get("confirm_token", ""),
                        confirm_res.get("question", ""),
                    )
                    reply_text = confirm_res.get("question") or confirm_res.get("summary") or "这一步仍需你再次确认，是否继续？"
                elif confirm_res.get("status") == "ok":
                    reply_text = confirm_res.get("summary") or "已为你完成手机操作。"
                else:
                    reply_text = confirm_res.get("message") or "手机操作未能完成，请查看手机当前画面。"
                await self.send_json({"session_id": self.session_id, "type": "llm", "emotion": "happy", "text": "😊"})
                await self.handle_tts_sentence(reply_text)
                await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
                self.remember_turn(query, reply_text)
                return

        # 2. LLM 流式对话推理
        weekdays = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]
        now_dt = beijing_now()
        now_str = now_dt.strftime(f"%Y年%m月%d日 {weekdays[now_dt.weekday()]} %H:%M")
        fast_reply = PERSONA_MANAGER.get_fast_reply(query, now_dt)
        if fast_reply:
            await self.handle_tts_sentence(fast_reply)
            await self.send_json({"type": "tts", "state": "stop"})
            self.remember_turn(query, fast_reply)
            logger.info(f"[FAST REPLY] {private_text(fast_reply)}")
            return

        # 智能预取排班上下文：如果问题涉及排班、上班、值班、日程、假期，秒级注入最新完整排班数据
        schedule_keywords = [
            "排班", "值班", "上班", "下班", "几点上班", "什么班", "有班", "日程", "安排", "有安排", "开会",
            "查房", "手术", "门诊", "休假", "放假", "轮休", "公休", "休息", "有空", "有事", "待办", "备忘",
            "今天干嘛", "明天干嘛", "什么时候", "哪天"
        ]
        task_lines = None
        if any(kw in query for kw in schedule_keywords):
            dev_tasks = await self.fetch_device_tasks()
            if dev_tasks:
                task_lines = [f"{t.get('text', '')}{' (已完成)' if t.get('done') else ''}" for t in dev_tasks[:35]]

        sys_prompt = PERSONA_MANAGER.build_system_prompt(
            now_str=now_str,
            pending_vision_active=pending_vision_active,
            pending_vision_goal=self.pending_vision_goal,
            pending_vision_question=self.pending_vision_question,
            task_lines=task_lines,
        )

        messages = [{"role": "system", "content": sys_prompt}]
        for turn in self.chat_history[-8:]:  # 保持近4轮上下文
            messages.append(turn)
        messages.append({"role": "user", "content": query})

        llm_cfg = get_runtime_llm_config()
        llm_url = llm_cfg["chat_url"]
        llm_model_name = llm_cfg["model"]
        headers = {"Content-Type": "application/json"}
        if llm_cfg.get("api_key"):
            headers["Authorization"] = f"Bearer {llm_cfg['api_key']}"

        # 智能工具意图路由：普通聊天绝不挂载 tools，大幅削减推理决策耗时；指令场景精准挂载
        has_action_intent = has_action_intent_for_query(query, has_pending_vision=pending_vision_active)
        deep_phone_goal = is_deep_phone_goal(query)

        payload = {
            "model": llm_model_name,
            "messages": messages,
            "stream": True,
            "temperature": PERSONA_MANAGER.get_temperature(),
            "max_tokens": llm_cfg.get("max_tokens", 256)
        }
        payload.update(llm_cfg.get("extra_options") or {})
        if has_action_intent:
            payload["tools"] = (
                [t for t in TOOLS_DEF if t["function"]["name"] != "control_iphone"]
                if deep_phone_goal
                else TOOLS_DEF
            )
            payload["tool_choice"] = "auto"

        full_reply = ""
        first_token_time = None
        audio_sent_any = False
        t_llm_start = time.time()

        # 三级全双工流式流水线 (Stage 1: LLM 极速产出 -> Stage 2: TTS 异步预取合成 -> Stage 3: PCM 零停顿流式下发)
        sentence_queue = asyncio.Queue(maxsize=8)
        audio_queue = asyncio.Queue(maxsize=1)
        synthesis_slots = asyncio.Semaphore(2)
        synthesis_tasks = set()

        async def llm_producer():
            nonlocal full_reply, first_token_time
            sentence_buffer = ""
            first_segment = True
            cancelled = False
            tool_calls_map = {}  # index -> {"id": "", "name": "", "arguments": ""}

            async def enqueue_segments():
                nonlocal sentence_buffer, first_segment
                while True:
                    sent, remaining = pop_tts_segment(sentence_buffer, first=first_segment)
                    if not sent:
                        return
                    sentence_buffer = remaining
                    clean = re.sub(r'[\r\n]+', ' ', sent)
                    clean = re.sub(r'[\U00010000-\U0010ffff\*#`~\\^]', '', clean).strip()
                    if clean:
                        await sentence_queue.put(clean)
                        first_segment = False

            try:
                session = await get_provider_session()
                client_timeout = aiohttp.ClientTimeout(total=25.0, connect=5.0, sock_read=15.0)
                async with session.post(llm_url, headers=headers, json=payload, timeout=client_timeout) as resp:
                    if resp.status != 200:
                        err_body = await resp.text()
                        logger.error(f"[LLM] 报错 HTTP {resp.status}: {err_body}")
                        return

                    async for line in resp.content:
                        if self.is_aborted:
                            logger.info("[LLM] 任务被主动打断，退出流式生成。")
                            break

                        line_str = line.decode('utf-8', errors='ignore').strip()
                        if not line_str.startswith("data: "):
                            continue
                        chunk_str = line_str[6:]
                        if chunk_str == "[DONE]":
                            break

                        try:
                            cj = json.loads(chunk_str)
                            delta = cj["choices"][0]["delta"]

                            # 1. 增量累积 Tool Calls 片段 (支持流式多 chunk 拼接参数，杜绝参数截断丢失)
                            if "tool_calls" in delta and delta["tool_calls"]:
                                for tc in delta["tool_calls"]:
                                    tc_idx = tc.get("index", 0)
                                    if tc_idx not in tool_calls_map:
                                        tool_calls_map[tc_idx] = {
                                            "id": tc.get("id", ""),
                                            "name": tc.get("function", {}).get("name", ""),
                                            "arguments": tc.get("function", {}).get("arguments", "")
                                        }
                                    else:
                                        if tc.get("id"):
                                            tool_calls_map[tc_idx]["id"] = tc["id"]
                                        fn = tc.get("function", {})
                                        if fn.get("name"):
                                            tool_calls_map[tc_idx]["name"] += fn["name"]
                                        if fn.get("arguments"):
                                            tool_calls_map[tc_idx]["arguments"] += fn["arguments"]

                            # 2. 普通文本流式产出
                            delta_content = delta.get("content", "")
                            if delta_content:
                                if first_token_time is None:
                                    first_token_time = time.time()
                                    logger.info(f"[LLM] 首字延迟: {first_token_time - t_llm_start:.2f}s")
                                    await self.send_json({
                                        "session_id": self.session_id,
                                        "type": "llm",
                                        "emotion": "happy",
                                        "text": "😊"
                                    })
                                full_reply += delta_content
                                sentence_buffer += delta_content

                                await enqueue_segments()
                        except Exception:
                            pass

                # 流式第一轮结束，如果捕获到硬件控制指令 (Tool Call)，开始完整执行与后续流式回复
                if tool_calls_map and not self.is_aborted:
                    assistant_tool_calls = []
                    tool_messages = []
                    for tc_idx, tc_item in sorted(tool_calls_map.items()):
                        fn_name = tc_item["name"]
                        args_str = tc_item["arguments"]
                        call_id = tc_item["id"] or f"call_{tc_idx}"
                        logger.info(f"⚡ [IOT TOOL CALL] 完整参数接收完毕: {fn_name}({private_text(args_str)})")
                        try:
                            fn_args = validate_tool_call(fn_name, args_str)
                        except (ValueError, TypeError) as exc:
                            logger.warning("[TOOL] 拒绝无效工具参数: %s (%s)", fn_name, type(exc).__name__)
                            assistant_tool_calls.append({"id": call_id, "type": "function", "function": {"name": fn_name, "arguments": args_str}})
                            tool_messages.append({"role": "tool", "tool_call_id": call_id, "content": json.dumps({"status": "error", "message": "工具参数无效，未执行任何操作；请向用户澄清所需参数。"}, ensure_ascii=False)})
                            continue

                        # 如果用户指令明显是 App 内深度操作（如微信给某人发消息、点外卖、App 内搜索加购），
                        # 而模型误选了简单的 control_iphone(open_app/search_content)，自动升级为 control_iphone_vision
                        if (
                            fn_name == "control_iphone"
                            and fn_args.get("action", "open_app") in ("open_app", "search_content")
                            and len(tool_calls_map) == 1
                            and is_deep_phone_goal(query)
                        ):
                            logger.info(f"[ROUTE UPGRADE] 检测到深度手机指令，自动将 control_iphone(open_app) 升级为 control_iphone_vision: {private_text(query)}")
                            fn_name = "control_iphone_vision"
                            fn_args = {"goal": query, "confirmed": False}
                            args_str = json.dumps(fn_args, ensure_ascii=False)

                        # 规范化 iPhone 控制参数 (拼音动态映射，确保 iOS Spotlight 能精准匹配任意 App 与内容)
                        if fn_name == "control_iphone":
                            action = fn_args.get("action", "open_app")
                            raw_app = str(fn_args.get("app", "")).strip()
                            raw_query = str(fn_args.get("query", "")).strip()

                            if action == "open_app":
                                target_app = ""
                                for k, v in SYSTEM_APP_MAP.items():
                                    if k in raw_app.lower():
                                        target_app = v
                                        break
                                if not target_app:
                                    if raw_app:
                                        target_app = to_pinyin(raw_app)
                                    else:
                                        for k, v in SYSTEM_APP_MAP.items():
                                            if k in query.lower():
                                                target_app = v
                                                break
                                fn_args["app"] = target_app

                            elif action == "search_content":
                                search_kw = raw_query or raw_app
                                if not search_kw:
                                    search_kw = re.sub(r'^(帮我|在手机上|在手机|给我)?(搜索|搜一下|搜搜|查一下|找一下|搜)\s*', '', query).strip()
                                fn_args["query"] = to_pinyin(search_kw)

                        # 规范化 add_schedule 的 title
                        if fn_name == "add_schedule":
                            raw_title = fn_args.get("title", "")
                            norm_title = normalize_schedule_title(raw_title, now_dt)
                            fn_args["title"] = norm_title

                        tool_result = {"status": "ok", "message": "指令已下发，尚未收到设备执行回执，不要声称已完成。"}

                        if fn_name == "query_schedule":
                            date_desc = fn_args.get("date_desc", "今天")
                            tasks = await self.fetch_device_tasks()
                            filtered = self.filter_tasks_by_date(tasks, date_desc, now_dt)
                            tool_result = {
                                "status": "ok" if isinstance(tasks, list) else "error",
                                "date_query": date_desc,
                                "schedule_list": filtered
                            }
                            logger.info(f"[QUERY SCHEDULE RESULT] {private_text(filtered)}")
                        elif fn_name == "control_iphone_vision":
                            # 保留本轮完整的多步指令。简短的追问仍由聊天模型补足前文。
                            vision_goal = str(fn_args.get("goal", "")).strip() or query
                            if is_deep_phone_goal(query) and re.search(
                                r"打开|进入|启动|微信|抖音|小红书|淘宝|支付宝|高德|哔哩哔哩|美团|饿了么", query
                            ):
                                vision_goal = query
                            vision_confirmed = False
                            confirm_token = ""
                            logger.info(f"[VISION TOOL] goal={private_text(vision_goal)} confirmed={vision_confirmed}")
                            tool_result = await self.execute_iphone_vision_goal(
                                vision_goal,
                                confirmed=vision_confirmed,
                                confirm_token=confirm_token,
                            )
                            if tool_result.get("status") == "needs_confirmation":
                                self.set_pending_vision(
                                    tool_result.get("goal") or vision_goal,
                                    tool_result.get("confirm_token", ""),
                                    tool_result.get("question", ""),
                                )
                            else:
                                self.clear_pending_vision()

                            if len(tool_calls_map) == 1 or tool_result.get("status") != "ok":
                                response_text = phone_reply(tool_result)
                                full_reply += response_text
                                sentence_buffer += response_text
                                await enqueue_segments()
                                if sentence_buffer.strip():
                                    await sentence_queue.put(sentence_buffer.strip())
                                return
                            # 后续对话模型只需摘要，不应收到截图路径、确认令牌和原始步骤。
                            tool_result = {"status": "ok", "message": phone_reply(tool_result)}
                            # 视觉失败直接如实返回，避免在错误画面上追加未经核验的 BLE 动作。
                        elif fn_name == "control_iphone":
                            action = fn_args.get("action", "open_app")
                            iphone_action_payload = {
                                "action": action,
                                "app": fn_args.get("app", ""),
                                "query": fn_args.get("query", "")
                            }
                            try:
                                if action == "open_app" and not iphone_action_payload["app"]:
                                    raise ValueError("请明确要打开的应用名称")
                                dev_res = await self.request_device_action(iphone_action_payload, timeout=12.0)
                                if not dev_res.get("connected"):
                                    tool_result = {
                                        "status": "error",
                                        "message": "iPhone 蓝牙未连接，请在手机「设置 -> 蓝牙」列表中连接「SmartDesk AI」"
                                    }
                                elif dev_res.get("status") == "ok":
                                    action_names = {
                                        "home": "返回主屏幕",
                                        "lock_screen": "手机锁屏",
                                        "screenshot": "截屏",
                                        "open_app": f"打开{raw_app or fn_args.get('app', '')}",
                                        "search_content": f"搜索{raw_query or fn_args.get('query', '')}",
                                        "vol_up": "调大手机音量",
                                        "vol_down": "调小手机音量",
                                        "mute": "手机静音",
                                        "pause": "暂停/播放",
                                        "next_track": "下一首",
                                        "prev_track": "上一首",
                                        "next_video": "切换下一个视频",
                                        "prev_video": "切换上一个视频",
                                        "siri": "呼出Siri",
                                        "app_switcher": "切换后台应用"
                                    }
                                    tool_result = {"status": "ok", "message": f"已执行：{action_names.get(action, action)}"}
                                else:
                                    err_code = str(dev_res.get("error", "执行失败"))
                                    if err_code == "mouse_not_subscribed":
                                        tool_result = {"status": "error", "message": "iPhone 尚未启用鼠标输入，请在辅助触控中连接 SmartDesk AI"}
                                    else:
                                        tool_result = {"status": "error", "message": f"手机控制失败: {err_code}"}
                            except Exception as e:
                                logger.warning(f"[CONTROL IPHONE] 未获得成功回执: {e}")
                                tool_result = {"status": "error", "message": f"未能确认手机操作结果：{e}。请检查当前页面；为避免重复操作，未自动重发。"}
                        elif fn_name == "set_persona":
                            patch = {}
                            if fn_args.get("persona"):
                                resolved_p = PERSONA_MANAGER.resolve_persona_id(str(fn_args.get("persona")))
                                if resolved_p:
                                    patch["persona_id"] = resolved_p
                            if fn_args.get("voice"):
                                resolved_v = resolve_voice_from_hint(str(fn_args.get("voice")))
                                if resolved_v:
                                    patch["voice"] = resolved_v
                            if fn_args.get("rate_pct") is not None:
                                patch["rate_pct"] = fn_args.get("rate_pct")
                            if fn_args.get("pitch_hz") is not None:
                                patch["pitch_hz"] = fn_args.get("pitch_hz")
                            if fn_args.get("user_title") is not None:
                                patch["user_title"] = str(fn_args.get("user_title"))
                            if fn_args.get("custom_prompt") is not None:
                                patch["custom_prompt"] = str(fn_args.get("custom_prompt"))

                            apply_preset_voice = bool(fn_args.get("apply_preset_voice", True)) and ("voice" not in patch)
                            if patch:
                                new_cfg, persona_changed = PERSONA_MANAGER.update(patch, apply_preset_voice=apply_preset_voice)
                                globals()["VOICE"] = new_cfg["voice"]
                                if persona_changed:
                                    for s in get_active_sessions():
                                        if hasattr(s, "chat_history"):
                                            s.chat_history.clear()
                                logger.info(
                                    f"[PERSONA] 语音切换生效: persona={new_cfg['persona_id']}({new_cfg['persona_name']}), "
                                    f"voice={new_cfg['voice']}({new_cfg['voice_name']}), rate={new_cfg['rate']}, pitch={new_cfg['pitch']}"
                                )
                                tool_result = {
                                    "status": "ok",
                                    "persona_name": new_cfg["persona_name"],
                                    "voice_name": new_cfg["voice_name"],
                                    "rate": new_cfg["rate"],
                                    "pitch": new_cfg["pitch"],
                                    "message": f"已切换为{new_cfg['persona_name']}性格与{new_cfg['voice_name']}音色，请立刻用新性格简短回应用户。",
                                }
                            else:
                                cur_cfg = PERSONA_MANAGER.get_config()
                                tool_result = {
                                    "status": "ok",
                                    "message": f"当前已是{cur_cfg['persona_name']}性格与{cur_cfg['voice_name']}音色，支持温柔贴心、元气活力、傲娇护短、毒舌损友、高冷管家、儒雅暖男、软萌治愈以及多种男女声和方言音色。",
                                }
                        else:
                            # 同步服务端日程存储（若启用 SQLite 托管）
                            if RUNTIME_STORE is not None:
                                if fn_name == "add_schedule" and fn_args.get("title"):
                                    try:
                                        RUNTIME_STORE.add_schedule(fn_args["title"])
                                    except ValueError:
                                        pass
                                elif fn_name == "clear_schedule":
                                    RUNTIME_STORE.clear_schedules()
                                elif fn_name == "set_volume" and self.device_id:
                                    RUNTIME_STORE.update_device_meta(self.device_id, config_patch={"volume": fn_args["volume"]})
                            # 立即下发 IoT 控制指令帧给 ESP32
                            iot_msg = {"type": "iot", "command": fn_name}
                            iot_msg.update(fn_args)
                            await self.send_json(iot_msg)

                        assistant_tool_calls.append({
                            "id": call_id,
                            "type": "function",
                            "function": {
                                "name": fn_name,
                                "arguments": args_str
                            }
                        })
                        tool_messages.append({
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": json.dumps(tool_result, ensure_ascii=False)
                        })

                    # 无论首轮是否有开场白，发起后续流式对话播报工具执行结果（汇报完成或明确错误）
                    if not self.is_aborted:
                        follow_messages = list(messages)
                        # 若刚刚切换了人设，立即刷新系统提示词，让确认回复直接用新性格开口
                        follow_messages[0] = {
                            "role": "system",
                            "content": PERSONA_MANAGER.build_system_prompt(
                                now_str=now_str,
                                pending_vision_active=self.has_pending_vision(),
                                pending_vision_goal=self.pending_vision_goal,
                                pending_vision_question=self.pending_vision_question,
                                task_lines=task_lines,
                            ),
                        }
                        asst_msg = {"role": "assistant", "tool_calls": assistant_tool_calls}
                        if full_reply.strip():
                            asst_msg["content"] = full_reply.strip()
                        follow_messages.append(asst_msg)
                        follow_messages.extend(tool_messages)

                        follow_payload = {
                            "model": llm_model_name,
                            "messages": follow_messages,
                            "stream": True,
                            "temperature": PERSONA_MANAGER.get_temperature(),
                            "max_tokens": llm_cfg.get("max_tokens", 256)
                        }
                        follow_payload.update(llm_cfg.get("extra_options") or {})
                        follow_timeout = aiohttp.ClientTimeout(total=15.0, connect=5.0, sock_read=12.0)
                        async with session.post(llm_url, headers=headers, json=follow_payload, timeout=follow_timeout) as follow_resp:
                            if follow_resp.status == 200:
                                async for f_line in follow_resp.content:
                                    if self.is_aborted: break
                                    fl_str = f_line.decode('utf-8', errors='ignore').strip()
                                    if not fl_str.startswith("data: ") or fl_str == "data: [DONE]": continue
                                    fcj = json.loads(fl_str[6:])
                                    f_delta = fcj["choices"][0]["delta"].get("content", "")
                                    if f_delta:
                                        if first_token_time is None:
                                            first_token_time = time.time()
                                            await self.send_json({
                                                "session_id": self.session_id,
                                                "type": "llm",
                                                "emotion": "happy",
                                                "text": "😊"
                                            })
                                        full_reply += f_delta
                                        sentence_buffer += f_delta
                                        await enqueue_segments()

                # 投递最后一段残句
                clean_last = re.sub(r'[\r\n]+', ' ', sentence_buffer).strip()
                clean_last = re.sub(r'[\U00010000-\U0010ffff]', '', clean_last)
                clean_last = re.sub(r'[\*#`~\\^]', '', clean_last).strip()
                if clean_last and not self.is_aborted:
                    await sentence_queue.put(clean_last)

            except asyncio.CancelledError:
                cancelled = True
                raise
            except Exception as e:
                logger.error(f"[LLM PRODUCER ERROR] {e}")
            finally:
                if not cancelled:
                    await sentence_queue.put(None)  # 终止哨兵

        async def synthesize_segment(sent):
            async with synthesis_slots:
                if self.is_aborted:
                    return b""
                start = time.monotonic()
                try:
                    raw_pcm = await self.synthesize_reply_pcm(sent)
                    logger.info("[TTS PREFETCH] %.2fs, %d bytes", time.monotonic() - start, len(raw_pcm))
                    return raw_pcm
                except Exception as error:
                    logger.error("[TTS SYNTH EXCEPTION] %s", error)
                    return b""

        async def tts_synthesizer():
            while not self.is_aborted:
                sent = await sentence_queue.get()
                if sent is None:
                    break
                if not re.search(r'[^\W_]', sent):
                    continue
                job = asyncio.create_task(synthesize_segment(sent))
                synthesis_tasks.add(job)
                job.add_done_callback(synthesis_tasks.discard)
                await audio_queue.put((sent, job))
            await audio_queue.put(None)

        async def audio_streamer():
            nonlocal audio_sent_any
            playback_deadline = 0.0
            try:
                while True:
                    item = await audio_queue.get()
                    if item is None or self.is_aborted:
                        break

                    sent_text, job = item
                    raw_pcm = await job
                    if not raw_pcm or self.is_aborted:
                        continue
                    audio_sent_any = True
                    logger.info(f"[TTS STREAM] 开始下发单句音频: 「{private_text(sent_text)}」")
                    await self.send_json({
                        "session_id": self.session_id,
                        "type": "tts",
                        "state": "sentence_start",
                        "text": sent_text,
                        "pcm_bytes": len(raw_pcm),
                    })

                    playback_deadline = await self.send_pcm_frames(raw_pcm, playback_deadline)

            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[AUDIO STREAMER ERROR] {e}")
                raise

        pipeline = [asyncio.create_task(stage()) for stage in (llm_producer, tts_synthesizer, audio_streamer)]
        try:
            await asyncio.gather(*pipeline)
        except asyncio.CancelledError:
            logger.info("[PIPELINE] 任务被取消 (打断或断开)")
            return
        except Exception as e:
            logger.error(f"[PIPELINE ERROR] {e}")
            return
        finally:
            pending = [*pipeline, *synthesis_tasks]
            for task in pending:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)

        if not self.is_aborted:
            if not full_reply.strip():
                logger.warning(f"[SESSION {self.session_id}] LLM 未能生成回复，播报兜底提示")
                fallback_msg = "网络开小差啦，请稍后再试~"
                await self.handle_tts_sentence(fallback_msg)
                full_reply = fallback_msg
            elif not audio_sent_any:
                # 兜底：若 LLM 已回复文字但所有 TTS 合成均失败，至少下发文本到屏幕，避免设备误显「没听清」
                logger.warning(f"[SESSION {self.session_id}] TTS 全程未产出音频，降级下发纯文本答复到屏幕")
                await self.send_json({
                    "session_id": self.session_id,
                    "type": "tts",
                    "state": "sentence_start",
                    "text": full_reply.strip(),
                })

            # 记录历史
            self.remember_turn(query, full_reply)
            # stop 表示 PCM 已发完，设备会继续播放缓冲中的尾音。
            await self.send_json({"session_id": self.session_id, "type": "tts", "state": "stop"})
            logger.info(
                f"[SESSION {self.session_id}] 对话完成: "
                f"Q:「{private_text(query)}」-> A:「{private_text(full_reply)}」"
            )

    async def handle_tts_sentence(self, sentence: str, tts_override: dict | None = None):
        """向设备发送单句文本并流式下发该句音频"""
        if self.is_aborted:
            return False
        # 彻底清洗表情包与非法字符，保证 TTS 发音完美纯净
        clean_text = re.sub(r'[\U00010000-\U0010ffff]', '', sentence)
        clean_text = re.sub(r'[\*#`~\\^]', '', clean_text).strip()
        if not clean_text:
            return False
        logger.info(f"[TTS SENTENCE] 「{private_text(clean_text)}」")
        return await self.synthesize_and_stream(clean_text, tts_override=tts_override)

    async def synthesize_and_stream(self, text: str, tts_override: dict | None = None):
        """使用选定音色引擎合成为 16kHz 16-bit mono PCM 并分包推送"""
        if self.is_aborted:
            return False

        try:
            raw_pcm = await self.synthesize_reply_pcm(text, tts_override)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[TTS SYNTHESIS ERROR] {e}")
            raw_pcm = b""
        if self.is_aborted:
            return False
        await self.send_json({
            "session_id": self.session_id,
            "type": "tts",
            "state": "sentence_start",
            "text": text,
            "pcm_bytes": len(raw_pcm or b""),
        })
        try:
            if not raw_pcm or self.is_aborted:
                return False

            await self.send_pcm_frames(raw_pcm)
            return not self.is_aborted
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.error(f"[TTS STREAM ERROR] {e}")
            return False

    async def synthesize_reply_pcm(self, text: str, tts_override: dict | None = None) -> bytes:
        voice, rate, pitch = PERSONA_MANAGER.get_tts_params(tts_override)
        if RUNTIME_STORE is None:
            return await synthesize_pcm(text, voice, rate, pitch, lambda: self.is_aborted)
        return await provider_synthesize_pcm(
            text, voice, rate, pitch,
            should_abort=lambda: self.is_aborted,
            tts_cfg=get_runtime_tts_config(),
        )

    async def send_pcm_frames(self, pcm: bytes, playback_deadline: float = 0.0) -> float:
        """Send up to 240 ms ahead of playback, carrying that lead across sentence boundaries."""
        loop = asyncio.get_running_loop()
        bytes_per_second = 16000 * 2
        # Keep each audio frame below the device's TCP MSS on the LAN.
        frame_bytes = 960
        lead_seconds = 0.24
        deadline = max(playback_deadline, loop.time())
        for offset in range(0, len(pcm), frame_bytes):
            frame = pcm[offset:offset + frame_bytes]
            duration = len(frame) / bytes_per_second
            delay = deadline + duration - lead_seconds - loop.time()
            if delay > 0:
                await asyncio.sleep(delay)
            if self.is_aborted:
                break
            await self.send_binary(frame)
            deadline = max(deadline, loop.time()) + duration
        return deadline


    async def handle_wake_check(self, pcm_bytes: bytes):
        """异步执行待机唤醒校验，避免阻塞 WebSocket 收包循环。"""
        try:
            if len(pcm_bytes) < 12000 or len(pcm_bytes) > MAX_UTTERANCE_BYTES:
                await self.send_json({"type": "wake_check", "wake": False, "text": ""})
                return
            try:
                sample_count = len(pcm_bytes) // 2
                samples = struct.unpack(f'<{sample_count}h', pcm_bytes)
                if samples:
                    dc_mean = sum(samples) / sample_count
                    centered = (
                        [min(32767, max(-32768, int(round(s - dc_mean)))) for s in samples]
                        if abs(dc_mean) > 8.0
                        else samples
                    )
                    max_amp = max(abs(s) for s in centered)
                    rms = math.sqrt(sum(s * s for s in centered) / sample_count)
                    if rms < 12.0 and max_amp < 70:
                        logger.info("[WAKE CHECK] 去直流后为静音 (RMS %.1f)，跳过 ASR", rms)
                        await self.send_json({"type": "wake_check", "wake": False, "text": ""})
                        return
                    if 30 < max_amp < 15000:
                        gain = min(6.0, 20000.0 / max_amp)
                        pcm_bytes = bytes(struct.pack(
                            f'<{sample_count}h',
                            *[min(32767, max(-32768, int(s * gain))) for s in centered]
                        ))
                        logger.info(f"[WAKE AGC] 动态增益激活: 原峰值 {max_amp} -> 提升 {gain:.2f}x (RMS {rms:.1f})")
                    elif abs(dc_mean) > 8.0:
                        pcm_bytes = bytes(struct.pack(f'<{sample_count}h', *centered))
            except Exception as agc_err:
                logger.warning(f"[WAKE AGC] 处理异常: {agc_err}")

            wav_data = pcm_to_wav(pcm_bytes, sample_rate=16000)
            query = await transcribe_audio(wav_data)
            wake_keywords = get_runtime_wake_words()
            has_wake = any(kw in query for kw in wake_keywords)
            logger.info(f"[WAKE CHECK] 转写: 「{private_text(query)}」-> 判定唤醒: {has_wake}")
            await self.send_json({"type": "wake_check", "wake": has_wake, "text": query})
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.error(f"[WAKE CHECK ERROR] {exc}")
            await self.send_json({"type": "wake_check", "wake": False, "text": ""})


async def ws_handler(websocket, *args):
    global ACTIVE_CONNECTIONS

    # 兼容 websockets 各种版本的调用签名
    if args:
        path = args[0]
    else:
        path = getattr(websocket.request, "path", "/")

    if not websocket_is_authorized(websocket):
        logger.warning(f"拒绝未授权 WebSocket 连接: {websocket.remote_address[0]}")
        await websocket.close(code=1008, reason="Unauthorized")
        return

    if ACTIVE_CONNECTIONS >= MAX_CONNECTIONS:
        logger.warning(f"连接数达到上限 {MAX_CONNECTIONS}，拒绝: {websocket.remote_address[0]}")
        await websocket.close(code=1013, reason="Gateway busy")
        return

    if not path.startswith(PATH) and path != "/":
        logger.warning(f"拒绝未授权路径连接: {path}")
        await websocket.close(code=1008, reason="Invalid path")
        return

    client_ip = websocket.remote_address[0]
    ACTIVE_CONNECTIONS += 1
    logger.info(f"✅ [新设备连接] IP: {client_ip}, Path: {path}")
    session = ClientSession(websocket)
    session.telemetry_task = asyncio.create_task(session.telemetry_loop())
    if isinstance(ACTIVE_SESSIONS, dict):
        ACTIVE_SESSIONS[session.session_id] = session
    else:
        ACTIVE_SESSIONS.add(session)
    wake_task = None

    try:
        async for message in websocket:
            if isinstance(message, str):
                try:
                    data = json.loads(message)
                    mtype = data.get("type", "")
                    
                    if mtype == "hello":
                        logger.info(f"[HELLO] 设备请求握手: version={data.get('version')}")
                        # 回复标准 XiaoZhi Hello 确认帧
                        await session.send_json({
                            "type": "hello",
                            "transport": "websocket",
                            "session_id": session.session_id,
                            "audio_params": {
                                "format": "pcm",
                                "sample_rate": 16000,
                                "channels": 1,
                                "frame_duration": 60
                            }
                        })
                    
                    elif mtype == "listen":
                        state = data.get("state", "")
                        if state == "start":
                            logger.info(f"[LISTEN] 设备开始录音 (mode={data.get('mode', 'auto')})...")
                            session.audio_buffer.clear()
                            session.is_aborted = False
                        elif state == "stop":
                            pcm_snapshot = bytes(session.audio_buffer)
                            session.audio_buffer.clear()
                            logger.info(f"[LISTEN] 设备录音结束，共捕获 {len(pcm_snapshot)} 字节 PCM，启动 AI 处理流水线...")
                            if not session.allow_request():
                                await session.send_json({"type": "tts", "state": "stop"})
                                continue
                            await session.start_active_task(lambda pcm=pcm_snapshot: session.process_user_audio(pcm))
                    
                    elif mtype == "abort":
                        await session.handle_abort()

                    elif mtype == "wake_start":
                        session.audio_buffer.clear()

                    elif mtype == "wake_check":
                        # 极速待机唤醒校验 (异步执行，避免阻塞设备回执与心跳)
                        pcm_bytes = bytes(session.audio_buffer)
                        session.audio_buffer.clear()
                        if not session.allow_request():
                            await session.send_json({"type": "wake_check", "wake": False, "text": ""})
                            continue
                        if wake_task and not wake_task.done():
                            wake_task.cancel()
                        wake_task = asyncio.create_task(session.handle_wake_check(pcm_bytes))

                    elif mtype in ["query", "text"]:
                        q_text = data.get("text", "").strip()[:512]
                        if q_text:
                            if not session.allow_request():
                                await session.send_json({"type": "tts", "state": "stop"})
                                continue
                            logger.info(f"[QUERY] 收到直接文本指令: 「{private_text(q_text)}」")
                            await session.start_active_task(lambda: session.process_user_query(q_text))

                    elif mtype == "iphone_action_result":
                        if not session.complete_device_request(data):
                            logger.warning(f"[DEVICE ACTION] 未匹配的回执 request_id={data.get('request_id', '')}")
                        
                except Exception as ex:
                    logger.error(f"[JSON PARSE ERROR] {type(ex).__name__}: {private_text(message)}")

            elif isinstance(message, bytes):
                # 收到音频二进制帧
                if len(session.audio_buffer) + len(message) > MAX_AUDIO_BYTES:
                    logger.warning(
                        f"[SESSION {session.session_id}] 音频缓冲超限 "
                        f"({len(session.audio_buffer) + len(message)} > {MAX_AUDIO_BYTES})"
                    )
                    session.audio_buffer.clear()
                    await websocket.close(code=1009, reason="Audio buffer too large")
                    break
                session.audio_buffer.extend(message)

    except websockets.exceptions.ConnectionClosed as e:
        logger.info(f"❌ [设备断开连接] IP: {client_ip}, code={e.code}, reason={e.reason}")
    except Exception as exc:
        logger.exception(f"❌ [WebSocket 处理异常] IP: {client_ip}: {exc}")
    finally:
        ACTIVE_CONNECTIONS = max(0, ACTIVE_CONNECTIONS - 1)
        if isinstance(ACTIVE_SESSIONS, dict):
            ACTIVE_SESSIONS.pop(session.session_id, None)
        else:
            ACTIVE_SESSIONS.discard(session)
        jobs = [job for job in (wake_task, session.telemetry_task, session.active_task) if job]
        for job in jobs:
            if not job.done():
                job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for future in list(session.device_requests.values()):
            if not future.done():
                future.set_exception(ConnectionError("device disconnected"))
        session.device_requests.clear()



OCR_PROMPT = r"""你是一个专业的医院科室排班表解析助手。
请仔细查看排班表图片，在表格或文字中精准查找指定医护人员的全部排班与值班记录。
按照日期先后顺序提取所有班次。严格输出 JSON 数组，不要使用 Markdown 代码块。
每条格式为 {"text": "日期 [班次] 时间或备注"}。
如果图片中没有找到该姓名，输出 []。"""


def ocr_cors_headers() -> dict:
    return {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "Authorization, Content-Type",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
        "Cache-Control": "no-store",
    }


async def handle_ocr_options(request):
    return web.Response(status=204, headers=ocr_cors_headers())


async def handle_persona_console(request):
    return web.Response(
        text=PERSONA_CONSOLE_HTML,
        content_type="text/html",
        charset="utf-8",
        headers={"Cache-Control": "no-store"},
    )


async def handle_persona_catalog(request):
    return web.json_response(
        PERSONA_MANAGER.get_public_catalog(),
        headers=ocr_cors_headers(),
    )


async def handle_persona_get(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response(
            {"status": "error", "msg": "unauthorized"},
            status=401,
            headers=ocr_cors_headers(),
        )
    cat = PERSONA_MANAGER.get_public_catalog()
    return web.json_response(
        {
            "status": "ok",
            "config": PERSONA_MANAGER.get_config(),
            "presets": cat["presets"],
            "voices": cat["voices"],
            "device_online": len(get_active_sessions()) > 0,
        },
        headers=ocr_cors_headers(),
    )


async def handle_persona_update(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response(
            {"status": "error", "msg": "unauthorized"},
            status=401,
            headers=ocr_cors_headers(),
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            {"status": "error", "msg": "invalid json"},
            status=400,
            headers=ocr_cors_headers(),
        )
    if not isinstance(body, dict):
        return web.json_response(
            {"status": "error", "msg": "json object required"},
            status=400,
            headers=ocr_cors_headers(),
        )

    try:
        validate_persona_body(body)
    except ValueError as exc:
        return web.json_response({"status": "error", "msg": str(exc)}, status=400, headers=ocr_cors_headers())

    patch = {}
    if "persona_id" in body:
        pid = str(body.get("persona_id", "")).strip()
        resolved_p = pid if pid in PERSONA_BY_ID else resolve_persona_from_hint(pid)
        if not resolved_p:
            return web.json_response(
                {"status": "error", "msg": f"未知的角色性格: {pid}"},
                status=400,
                headers=ocr_cors_headers(),
            )
        patch["persona_id"] = resolved_p

    if "voice" in body and body.get("voice") is not None:
        v = str(body.get("voice", "")).strip()
        resolved_v = v if v in VOICE_BY_ID else resolve_voice_from_hint(v)
        if not resolved_v:
            return web.json_response(
                {"status": "error", "msg": f"不支持的音色: {v}"},
                status=400,
                headers=ocr_cors_headers(),
            )
        patch["voice"] = resolved_v

    for key in ("rate_pct", "pitch_hz", "user_title", "custom_prompt"):
        if key in body and body.get(key) is not None:
            patch[key] = body.get(key)

    apply_preset_voice = bool(body.get("apply_preset_voice", False))
    try:
        new_cfg, persona_changed = PERSONA_MANAGER.update(patch, apply_preset_voice=apply_preset_voice)
    except OSError:
        return web.json_response({"status": "error", "msg": "角色配置保存失败，请检查磁盘空间与权限"}, status=503, headers=ocr_cors_headers())
    globals()["VOICE"] = new_cfg["voice"]
    if persona_changed:
        for s in get_active_sessions():
            if hasattr(s, "chat_history"):
                s.chat_history.clear()

    logger.info(
        f"[PERSONA API] 配置已更新: persona={new_cfg['persona_id']}({new_cfg['persona_name']}), "
        f"voice={new_cfg['voice']}({new_cfg['voice_name']}), rate={new_cfg['rate']}, pitch={new_cfg['pitch']}"
    )
    return web.json_response(
        {"status": "ok", "config": new_cfg, "persona_changed": persona_changed},
        headers=ocr_cors_headers(),
    )


async def handle_persona_preview(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response(
            {"status": "error", "msg": "unauthorized"},
            status=401,
            headers=ocr_cors_headers(),
        )
    try:
        body = await request.json()
        validate_persona_body(body)
    except (ValueError, TypeError):
        return web.json_response({"status": "error", "msg": "invalid preview settings"}, status=400, headers=ocr_cors_headers())

    targets = get_active_sessions()
    if not targets:
        return web.json_response(
            {"status": "error", "msg": "桌面设备未在线，无法实机试听"},
            status=503,
            headers=ocr_cors_headers(),
        )

    override = {}
    if body.get("voice"):
        override["voice"] = str(body.get("voice")).strip()
    if body.get("rate_pct") is not None:
        override["rate_pct"] = body.get("rate_pct")
    if body.get("pitch_hz") is not None:
        override["pitch_hz"] = body.get("pitch_hz")

    pid = str(body.get("persona_id", "")).strip() or None
    text = str(body.get("text", "")).strip()[:160] or PERSONA_MANAGER.get_preview_text(pid)

    if any(speech_is_busy(s) for s in targets):
        return web.json_response({"status": "busy", "msg": "设备正在对话或播报，请结束后试听"}, status=409, headers=ocr_cors_headers())
    if not await play_external_speech(targets, text, override):
        return web.json_response({"status": "error", "msg": "语音合成或播放失败，请稍后重试"}, status=502, headers=ocr_cors_headers())
    used_voice, used_rate, used_pitch = PERSONA_MANAGER.get_tts_params(override)
    return web.json_response(
        {
            "status": "ok",
            "text": text,
            "voice": used_voice,
            "rate": used_rate,
            "pitch": used_pitch,
        },
        headers=ocr_cors_headers(),
    )


async def handle_health(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)
    pcfg = PERSONA_MANAGER.get_config()
    return web.json_response({
        "status": "ok",
        "uptime_sec": int(time.time() - PROCESS_STARTED_AT),
        "active_connections": ACTIVE_CONNECTIONS,
        "max_connections": MAX_CONNECTIONS,
        "provider": MODEL_CONFIG.provider,
        "asr_provider": MODEL_CONFIG.asr_provider,
        "model": LLM_MODEL,
        "voice": pcfg["voice"],
        "voice_name": pcfg["voice_name"],
        "rate": pcfg["rate"],
        "pitch": pcfg["pitch"],
        "persona_id": pcfg["persona_id"],
        "persona_name": pcfg["persona_name"],
    })


async def handle_device_action(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "message": "unauthorized"}, status=401)
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"status": "error", "message": "invalid json"}, status=400)
    if not isinstance(payload, dict) or not isinstance(payload.get("action"), str) or not payload["action"].strip():
        return web.json_response({"status": "error", "message": "action required"}, status=400)

    try:
        validate_fields(payload, {"app": str, "query": str, "text": str})
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)

    # 规范化 open_app 与 search_content 参数为拼音
    act = payload.get("action")
    if act == "open_app":
        app_raw = str(payload.get("app", "")).strip()
        target_app = SYSTEM_APP_MAP.get(app_raw.lower())
        if not target_app:
            if not app_raw:
                return web.json_response({"status": "error", "message": "app required"}, status=400)
            target_app = to_pinyin(app_raw)
        payload["app"] = target_app
    elif act == "search_content":
        q_raw = str(payload.get("query", "")).strip()
        if q_raw:
            payload["query"] = to_pinyin(q_raw)

    try:
        validate_device_payload(payload)
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)

    targets = get_active_sessions()
    if not targets:
        return web.json_response(
            {"status": "error", "message": "device websocket is not connected", "error": "device_offline"},
            status=503,
        )

    # ACTIVE_SESSIONS 保序，最后一个为最新注册的设备会话。
    session = targets[-1]
    try:
        result = await session.request_device_action(payload, timeout=12.0)
    except TimeoutError:
        logger.warning(f"[DEVICE ACTION] WebSocket ACK 超时，关闭疑似半开连接 {session.session_id}")
        await session.ws.close(code=1011, reason="device action timeout")
        return web.json_response(
            {"status": "error", "message": "device did not acknowledge the action", "error": "device_timeout"},
            status=504,
        )
    except Exception as exc:
        logger.warning(f"[DEVICE ACTION] 下发失败: {exc}")
        return web.json_response(
            {"status": "error", "message": "device websocket unavailable", "error": "device_offline"},
            status=503,
        )

    if str(result.get("status", "")) == "ok":
        return web.json_response(result)
    error_code = str(result.get("error", "device_action_failed"))
    status = 409 if error_code in {"iphone_not_connected", "mouse_not_subscribed"} else 400
    return web.json_response(
        {"status": "error", "message": error_code, "device": result},
        status=status,
    )


async def handle_device_status(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "message": "unauthorized"}, status=401)
    targets = get_active_sessions()
    if not targets:
        return web.json_response(
            {"status": "error", "message": "device websocket is not connected", "error": "device_offline"},
            status=503,
        )
    try:
        result = await targets[-1].request_device_action({"action": "status"}, timeout=4.0)
    except TimeoutError:
        return web.json_response(
            {"status": "error", "message": "device did not answer status probe", "error": "device_timeout"},
            status=504,
        )
    except Exception:
        return web.json_response(
            {"status": "error", "message": "device websocket unavailable", "error": "device_offline"},
            status=503,
        )
    return web.json_response(result)


async def handle_device_schedule(request):
    """通过激活的 WebSocket 会话安全下发日历/日程清理与添加指令。"""
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "message": "unauthorized"}, status=401)
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"status": "error", "message": "invalid json"}, status=400)
    if not isinstance(payload, dict):
        return web.json_response({"status": "error", "message": "json object required"}, status=400)

    try:
        validate_fields(payload, {"clear": bool, "title": str, "switch_view": str, "items": list})
        if "items" in payload and (len(payload["items"]) > 80 or any(type(item) is not str or not item.strip() for item in payload["items"])):
            raise ValueError("items must contain at most 80 nonempty strings")
        if "switch_view" in payload and payload["switch_view"] not in {"calendar", "clock", "pc_monitor"}:
            raise ValueError("invalid view")
        raw_titles = payload.get("items", [payload["title"]] if payload.get("title", "").strip() else [])
        normalized = [normalize_schedule_title(title, beijing_now()) for title in raw_titles]
        if any(len(title.encode("utf-8")) > 160 for title in normalized):
            raise ValueError("schedule title exceeds 160 UTF-8 bytes")
    except ValueError as exc:
        return web.json_response({"status": "error", "message": str(exc)}, status=400)

    targets = get_active_sessions()
    if not targets:
        return web.json_response(
            {"status": "error", "message": "device websocket is not connected", "error": "device_offline"},
            status=503,
        )

    session = targets[-1]
    applied = []

    if payload.get("clear"):
        await session.send_json({"type": "iot", "command": "clear_schedule"})
        applied.append("clear_schedule")

    added_titles = []
    for norm_title in normalized:
        await session.send_json({"type": "iot", "command": "add_schedule", "title": norm_title})
        added_titles.append(norm_title)
        applied.append(f"add_schedule:{norm_title}")

    view = str(payload.get("switch_view", "")).strip()
    if view in {"calendar", "clock", "pc_monitor"}:
        await session.send_json({"type": "iot", "command": "switch_view", "view": view})
        applied.append(f"switch_view:{view}")

    if not applied:
        return web.json_response({"status": "error", "message": "no schedule operation specified"}, status=400)
    return web.json_response({"status": "ok", "applied": applied, "added_titles": added_titles})


async def handle_say(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "msg": "unauthorized"}, status=401)
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"status": "error", "msg": "invalid json"}, status=400)
    try:
        validate_fields(body, {"text": str})
    except ValueError as exc:
        return web.json_response({"status": "error", "msg": str(exc)}, status=400)
    text = str(body.get("text", "")).strip()[:512]
    if not text:
        return web.json_response({"status": "error", "msg": "text required"}, status=400)
    targets = get_active_sessions()
    if not targets:
        return web.json_response({"status": "error", "msg": "no device connected"}, status=503)
    if any(speech_is_busy(s) for s in targets):
        return web.json_response({"status": "busy", "msg": "设备正在对话或播报，请稍后重试"}, status=409)
    if not await play_external_speech(targets, text):
        return web.json_response({"status": "error", "msg": "语音合成或播放失败"}, status=502)
    return web.json_response({"status": "ok", "targets": len(targets), "chars": len(text)})


async def handle_ocr(request):
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response(
            {"status": "error", "msg": "unauthorized"},
            status=401,
            headers=ocr_cors_headers(),
        )
    try:
        body = await request.json()
    except Exception:
        return web.json_response(
            {"status": "error", "msg": "invalid json"},
            status=400,
            headers=ocr_cors_headers(),
        )

    try:
        validate_fields(body, {"name": str, "image": str})
    except ValueError as exc:
        return web.json_response({"status": "error", "msg": str(exc)}, status=400, headers=ocr_cors_headers())
    name = str(body.get("name", "")).strip()[:60]
    image_url = str(body.get("image", ""))
    if not name:
        return web.json_response(
            {"status": "error", "msg": "name required"},
            status=400,
            headers=ocr_cors_headers(),
        )
    if not image_url.startswith("data:image/") or len(image_url) > 2 * 1024 * 1024:
        return web.json_response(
            {"status": "error", "msg": "image must be a data URL smaller than 2MB"},
            status=413,
            headers=ocr_cors_headers(),
        )

    payload = {
        "model": OCR_MODEL,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": OCR_PROMPT + f"\n目标姓名：{name}"},
                {"type": "image_url", "image_url": {"url": image_url}},
            ],
        }],
    }
    payload.update(MODEL_CONFIG.chat_options(OCR_MODEL))
    headers = {
        "Authorization": f"Bearer {MODEL_CONFIG.key}",
        "Content-Type": "application/json",
    }
    try:
        session = await get_provider_session()
        async with session.post(
            MODEL_CONFIG.chat_url,
            headers=headers,
            json=payload,
            timeout=aiohttp.ClientTimeout(total=30.0, connect=5.0, sock_read=25.0),
        ) as response:
            response_body = await response.text()
            if response.status != 200:
                logger.error(f"[OCR] 上游错误 HTTP {response.status}: {response_body[:300]}")
                return web.json_response(
                    {"status": "error", "msg": "vision provider failed"},
                    status=502,
                    headers=ocr_cors_headers(),
                )
        result = json.loads(response_body)
        content = result["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*", "", content)
            content = re.sub(r"\s*```$", "", content)
        items = json.loads(content)
        if not isinstance(items, list):
            raise ValueError("OCR result is not a list")
        clean_items = []
        for item in items[:80]:
            text = str(item.get("text", "") if isinstance(item, dict) else item).strip()
            if text:
                clean_items.append({"text": text[:160]})
        return web.json_response(
            {"status": "ok", "items": clean_items},
            headers=ocr_cors_headers(),
        )
    except Exception as exc:
        logger.error(f"[OCR] 解析失败: {exc}")
        return web.json_response(
            {"status": "error", "msg": "invalid vision response"},
            status=502,
            headers=ocr_cors_headers(),
        )


async def handle_bridge_proxy(request):
    """将局域网内 iPhone 快捷指令的截屏回传/剪贴板同步请求安全转发给本机视觉控制器。"""
    if not token_is_valid(get_bearer_token(request.headers)):
        return web.json_response({"status": "error", "message": "unauthorized"}, status=401)
    tail = request.match_info.get("tail", "").lstrip("/")
    allowed_paths = {"sync": {"POST"}, "clipboard": {"GET"}, "info": {"GET"}}
    if tail not in allowed_paths or getattr(request, "method", "") not in allowed_paths.get(tail, set()):
        return web.json_response({"status": "error", "message": "invalid bridge path"}, status=400)
    target_url = f"{get_runtime_vision_url()}/api/iphone/bridge/{tail}"
    if request.query_string:
        target_url += f"?{request.query_string}"

    body = await request.read()
    headers = {"Authorization": f"Bearer {get_runtime_gateway_token()}"}
    ct = request.headers.get("Content-Type")
    if ct:
        headers["Content-Type"] = ct
    try:
        timeout = aiohttp.ClientTimeout(total=15.0, connect=3.0, sock_read=12.0)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.request(request.method, target_url, data=body, headers=headers) as resp:
                resp_body = await resp.read()
                resp_ct = resp.headers.get("Content-Type", "application/json")
                return web.Response(body=resp_body, status=resp.status, content_type=resp_ct.split(";")[0])
    except Exception as exc:
        logger.warning(f"[BRIDGE PROXY] 转发视觉服务失败: {exc}")
        return web.json_response(
            {"status": "error", "message": "vision controller unreachable"},
            status=503,
        )


async def main():
    if not MODEL_CONFIG.key or not MODEL_CONFIG.asr_key:
        raise RuntimeError("对话或语音识别服务的 API Key 未配置")
    if len(GATEWAY_TOKEN) < 16:
        raise RuntimeError("GATEWAY_TOKEN 未配置或长度不足 16 位")

    local_ip = get_local_ip()
    pcfg = PERSONA_MANAGER.get_config()
    print("=" * 65)
    print(" 🚀 SmartDeskDisplay - XiaoZhi WebSocket AI Gateway")
    print("=" * 65)
    print(f" 本机局域网 IP:   {local_ip}")
    print(f" WebSocket 地址:  ws://{local_ip}:{PORT}{PATH}")
    print(f" 音色与角色面板:  http://{local_ip}:{HTTP_PORT}/")
    print(f" OCR API 地址:    http://{local_ip}:{HTTP_PORT}/api/ocr")
    print(f" 快捷指令桥接:    http://{local_ip}:{HTTP_PORT}/api/iphone/bridge/sync")
    print(f" 当前角色/音色:   {pcfg['persona_name']} · {pcfg['voice_name']} ({pcfg['rate']}, {pcfg['pitch']})")
    print(f" 鉴权:            Bearer <GATEWAY_TOKEN>")
    print(f" 状态:           等待 ESP32 设备连接...")
    print("=" * 65)

    http_app = web.Application(client_max_size=12 * 1024 * 1024)
    http_app.router.add_get("/", handle_persona_console)
    http_app.router.add_get("/persona", handle_persona_console)
    http_app.router.add_get("/api/persona/catalog", handle_persona_catalog)
    http_app.router.add_route("OPTIONS", "/api/persona", handle_ocr_options)
    http_app.router.add_get("/api/persona", handle_persona_get)
    http_app.router.add_post("/api/persona", handle_persona_update)
    http_app.router.add_route("OPTIONS", "/api/persona/preview", handle_ocr_options)
    http_app.router.add_post("/api/persona/preview", handle_persona_preview)
    http_app.router.add_route("OPTIONS", "/api/ocr", handle_ocr_options)
    http_app.router.add_post("/api/ocr", handle_ocr)
    http_app.router.add_post("/api/say", handle_say)
    http_app.router.add_post("/api/device/iphone_action", handle_device_action)
    http_app.router.add_post("/api/device/schedule", handle_device_schedule)
    http_app.router.add_get("/api/device/status", handle_device_status)
    http_app.router.add_get("/api/iphone/bridge/{tail:.*}", handle_bridge_proxy)
    http_app.router.add_post("/api/iphone/bridge/{tail:.*}", handle_bridge_proxy)
    http_app.router.add_get("/healthz", handle_health)
    runner = web.AppRunner(http_app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, BIND_HOST, HTTP_PORT)
    await site.start()

    try:
        async with websockets.serve(
            ws_handler,
            BIND_HOST,
            PORT,
            max_size=64 * 1024,
            max_queue=4,
            ping_interval=15,
            ping_timeout=30,
        ):
            await asyncio.Future()  # 持续运行
    finally:
        await runner.cleanup()
        if _PROVIDER_SESSION and not _PROVIDER_SESSION.closed:
            await _PROVIDER_SESSION.close()

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n网关已安全关闭。")
