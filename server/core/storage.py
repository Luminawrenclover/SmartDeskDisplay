"""SQLite-backed hot-reloadable configuration, device registry, personas, schedules, and OTA metadata."""
from __future__ import annotations

import contextlib
import copy
import json
import os
import pathlib
import secrets
import sqlite3
import threading
import time
from typing import Any, Optional

from core.auth import (
    generate_activation_code,
    generate_device_token,
    hash_password,
    hash_token,
    mask_secret,
    verify_password,
)

ROOT_DIR = pathlib.Path(__file__).resolve().parents[2]
DEFAULT_DATA_DIR = pathlib.Path(os.environ.get("SMARTDESK_DATA_DIR", str(ROOT_DIR / "data")))

DEFAULT_WAKE_WORDS = ["噜噜", "小智", "小助手", "lulu"]
VALID_PET_THEMES = ("capylulu", "capylulu_dark", "matcha_frog", "shiba", "retro_bot", "astro_dark")

OCR_TEMPLATES: dict[str, dict[str, str]] = {
    "general": {
        "id": "general",
        "name": "通用日程 / 值班表",
        "prompt": (
            "你是一个专业的日程与排班表图片解析助手。"
            "请仔细查看图片中的表格或文字，提取目标人员（若未指定则提取全部）的日程、班次或安排。"
            "按日期先后顺序输出严格的 JSON 数组，不要使用 Markdown 代码块。"
            '每条格式为 {"text": "MM/DD 事项或班次 时间或备注"}。'
            "如果图片中没有找到对应内容，输出 []。"
        ),
    },
    "hospital": {
        "id": "hospital",
        "name": "医院科室排班表",
        "prompt": (
            "你是一个专业的医院科室排班表解析助手。"
            "请仔细查看排班表图片，在表格或文字中精准查找指定医护人员的全部排班与值班记录。"
            "按照日期先后顺序提取所有班次。严格输出 JSON 数组，不要使用 Markdown 代码块。"
            '每条格式为 {"text": "MM/DD [班次] 时间或备注"}。'
            "如果图片中没有找到该姓名，输出 []。"
        ),
    },
    "course": {
        "id": "course",
        "name": "课程表 / 学习计划",
        "prompt": (
            "你是一个课程表与学习计划解析助手。"
            "请从图片中提取每节课或学习安排的日期/星期、时间段与课程名称。"
            "严格输出 JSON 数组，不要使用 Markdown 代码块。"
            '每条格式为 {"text": "MM/DD 或 每天 课程名 时间/教室"}。'
        ),
    },
    "custom": {
        "id": "custom",
        "name": "自定义解析规则",
        "prompt": "",
    },
}


def default_settings_dict() -> dict[str, Any]:
    return {
        "auth": {
            "initialized": False,
            "password_hash": "",
            "password_salt": "",
            "session_secret": secrets.token_hex(32),
            "legacy_gateway_token": "",
        },
        "llm": {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "model": "deepseek-chat",
            "disable_thinking": True,
            "max_tokens": 256,
        },
        "vlm": {
            "enabled": True,
            "use_llm_credentials": True,
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "",
            "model": "deepseek-flash",
            "fallback_model": "",
        },
        "asr": {
            "provider": "siliconflow",
            "base_url": "https://api.siliconflow.cn/v1/audio/transcriptions",
            "api_key": "",
            "model": "FunAudioLLM/SenseVoiceSmall",
            "use_llm_key": False,
        },
        "tts": {
            "provider": "edge_tts",
            "base_url": "",
            "api_key": "",
            "model": "",
            "voice": "zh-CN-XiaoxiaoNeural",
            "rate_pct": 0,
            "pitch_hz": 0,
        },
        "weather": {
            "city_name": "北京",
            "latitude": 39.9042,
            "longitude": 116.4074,
            "refresh_minutes": 30,
        },
        "assistant": {
            "name": "小智",
            "wake_words": list(DEFAULT_WAKE_WORDS),
            "ocr_template": "general",
            "ocr_custom_prompt": "",
            "log_transcripts": False,
        },
        "plugins": {
            "pc_monitor_enabled": True,
            "iphone_vision_enabled": False,
            "vision_url": "http://127.0.0.1:8002",
        },
    }


def deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


class ConfigStore:
    """Thread-safe SQLite store for SmartDesk Server settings, devices, activations, schedules, and OTA."""

    def __init__(self, db_path: Optional[pathlib.Path | str] = None, auto_migrate_env: bool = True):
        if db_path is None:
            DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
            self.db_path = DEFAULT_DATA_DIR / "smartdesk.db"
        else:
            self.db_path = pathlib.Path(db_path)
            self.db_path.parent.mkdir(parents=True, exist_ok=True)

        self._lock = threading.RLock()
        self._init_schema()
        self._ensure_default_settings(auto_migrate_env=auto_migrate_env)
        try:
            os.chmod(self.db_path, 0o600)
        except OSError:
            pass

    @contextlib.contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    client_id TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL DEFAULT '桌面智能屏',
                    token_hash TEXT NOT NULL,
                    board TEXT NOT NULL DEFAULT 'esp32-s3-devkitc-1',
                    firmware_version TEXT NOT NULL DEFAULT '0.0.0',
                    bound_at REAL NOT NULL,
                    last_seen REAL NOT NULL,
                    last_ip TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL DEFAULT '{}'
                );
                CREATE TABLE IF NOT EXISTS activations (
                    code TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    client_id TEXT NOT NULL DEFAULT '',
                    challenge TEXT NOT NULL,
                    board TEXT NOT NULL DEFAULT 'esp32-s3-devkitc-1',
                    firmware_version TEXT NOT NULL DEFAULT '0.0.0',
                    created_at REAL NOT NULL,
                    expires_at REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    pending_token TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS custom_personas (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    badge TEXT NOT NULL DEFAULT '自定义',
                    summary TEXT NOT NULL DEFAULT '',
                    config_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS schedules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL DEFAULT 'default',
                    text TEXT NOT NULL,
                    done INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS firmware_releases (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    version TEXT NOT NULL,
                    board TEXT NOT NULL DEFAULT 'esp32-s3-devkitc-1',
                    filename TEXT NOT NULL,
                    sha256 TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    uploaded_at REAL NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1
                );
                """
            )

    def _ensure_default_settings(self, auto_migrate_env: bool = True) -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM settings").fetchone()
            if row and row["cnt"] > 0:
                # Ensure any newly added setting sections exist
                defaults = default_settings_dict()
                existing = {
                    r["key"]: json.loads(r["value"])
                    for r in conn.execute("SELECT key, value FROM settings").fetchall()
                }
                now = time.time()
                for section, default_val in defaults.items():
                    if section not in existing:
                        conn.execute(
                            "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                            (section, json.dumps(default_val, ensure_ascii=False), now),
                        )
                    else:
                        merged = deep_merge(default_val, existing[section])
                        if merged != existing[section]:
                            conn.execute(
                                "UPDATE settings SET value=?, updated_at=? WHERE key=?",
                                (json.dumps(merged, ensure_ascii=False), now, section),
                            )
                return

            defaults = default_settings_dict()
            if auto_migrate_env:
                self._apply_env_seed(defaults)
            now = time.time()
            for section, val in defaults.items():
                conn.execute(
                    "INSERT INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                    (section, json.dumps(val, ensure_ascii=False), now),
                )

    def _apply_env_seed(self, cfg: dict[str, Any]) -> None:
        """Seed initial defaults from environment variables if user already had a .env file."""
        env = os.environ
        ai_provider = env.get("AI_PROVIDER", "").strip().lower()
        ds_key = env.get("DEEPSEEK_API_KEY", "").strip()
        zp_key = env.get("ZHIPU_API_KEY", "").strip()
        oai_key = env.get("OPENAI_API_KEY", "").strip()
        sf_key = env.get("SILICONFLOW_API_KEY", "").strip()
        gw_token = env.get("GATEWAY_TOKEN", "").strip()

        if gw_token and len(gw_token) >= 16 and not gw_token.startswith("replace_with"):
            cfg["auth"]["legacy_gateway_token"] = gw_token

        if ai_provider == "deepseek" or (not ai_provider and ds_key and not ds_key.startswith("your_")):
            cfg["llm"]["provider"] = "deepseek"
            cfg["llm"]["base_url"] = "https://api.deepseek.com/v1"
            if ds_key and not ds_key.startswith("your_"):
                cfg["llm"]["api_key"] = ds_key
            cfg["llm"]["model"] = env.get("LLM_MODEL", "deepseek-flash").strip() or "deepseek-flash"
            cfg["vlm"]["provider"] = "deepseek"
            cfg["vlm"]["base_url"] = "https://api.deepseek.com/v1"
            cfg["vlm"]["model"] = env.get("VLM_MODEL", "deepseek-flash").strip() or "deepseek-flash"
            cfg["vlm"]["use_llm_credentials"] = True
        elif ai_provider == "zhipu" or (zp_key and not zp_key.startswith("your_")):
            cfg["llm"]["provider"] = "zhipu"
            cfg["llm"]["base_url"] = "https://open.bigmodel.cn/api/paas/v4"
            cfg["llm"]["api_key"] = zp_key
            cfg["llm"]["model"] = env.get("LLM_MODEL", "glm-4-flash").strip() or "glm-4-flash"
            cfg["vlm"]["provider"] = "zhipu"
            cfg["vlm"]["base_url"] = "https://open.bigmodel.cn/api/paas/v4"
            cfg["vlm"]["model"] = env.get("VLM_MODEL", "glm-4.5v").strip() or "glm-4.5v"
            cfg["vlm"]["fallback_model"] = env.get("VLM_FALLBACK_MODEL", "").strip()
            cfg["vlm"]["use_llm_credentials"] = True
        elif oai_key:
            cfg["llm"]["provider"] = "openai"
            cfg["llm"]["base_url"] = "https://api.openai.com/v1"
            cfg["llm"]["api_key"] = oai_key
            cfg["llm"]["model"] = env.get("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"

        asr_prov = env.get("ASR_PROVIDER", "").strip().lower()
        if asr_prov == "deepseek" or (not asr_prov and ds_key and not ds_key.startswith("your_")):
            cfg["asr"]["provider"] = "deepseek"
            cfg["asr"]["base_url"] = "https://api.deepseek.com/v1/tools/asr"
            cfg["asr"]["api_key"] = ds_key if not ds_key.startswith("your_") else ""
            cfg["asr"]["model"] = ""
            cfg["asr"]["use_llm_key"] = cfg["llm"]["provider"] == "deepseek"
        elif asr_prov == "zhipu" or (not asr_prov and zp_key):
            cfg["asr"]["provider"] = "zhipu"
            cfg["asr"]["base_url"] = "https://open.bigmodel.cn/api/paas/v4/audio/transcriptions"
            cfg["asr"]["api_key"] = zp_key
            cfg["asr"]["model"] = "glm-asr-2512"
            cfg["asr"]["use_llm_key"] = cfg["llm"]["provider"] == "zhipu"
        elif sf_key:
            cfg["asr"]["provider"] = "siliconflow"
            cfg["asr"]["base_url"] = "https://api.siliconflow.cn/v1/audio/transcriptions"
            cfg["asr"]["api_key"] = sf_key
            cfg["asr"]["model"] = "FunAudioLLM/SenseVoiceSmall"

        if env.get("VISION_URL"):
            cfg["plugins"]["vision_url"] = env["VISION_URL"].strip()
        if env.get("LOG_TRANSCRIPTS", "").strip().lower() in {"1", "true", "yes", "on"}:
            cfg["assistant"]["log_transcripts"] = True

    # ==================== Settings CRUD ====================

    def get_all_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            out = default_settings_dict()
            for r in rows:
                try:
                    parsed = json.loads(r["value"])
                    if r["key"] in out and isinstance(out[r["key"]], dict) and isinstance(parsed, dict):
                        out[r["key"]] = deep_merge(out[r["key"]], parsed)
                    else:
                        out[r["key"]] = parsed
                except Exception:
                    pass
            return out

    def get_section(self, section: str) -> dict[str, Any]:
        return self.get_all_settings().get(section, {})

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Hot-update one or more setting sections. Masked/empty secret placeholders preserve existing secrets."""
        with self._lock:
            current = self.get_all_settings()
            now = time.time()
            with self._connect() as conn:
                for section, val in patch.items():
                    if section not in current or not isinstance(val, dict):
                        continue
                    if section == "auth":
                        # Auth passwords must go through set_admin_password / set_legacy_token
                        continue
                    cleaned = copy.deepcopy(val)
                    # Preserve existing api_key when UI sends empty or masked value unless explicitly cleared
                    if "api_key" in cleaned:
                        raw_key = str(cleaned["api_key"] or "").strip()
                        if raw_key == "" or "..." in raw_key or set(raw_key) == {"*"}:
                            if not cleaned.get("clear_api_key"):
                                cleaned["api_key"] = current[section].get("api_key", "")
                            else:
                                cleaned["api_key"] = ""
                        cleaned.pop("clear_api_key", None)
                    merged = deep_merge(current[section], cleaned)
                    conn.execute(
                        "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES(?, ?, ?)",
                        (section, json.dumps(merged, ensure_ascii=False), now),
                    )
                    current[section] = merged
            return current

    def get_public_settings(self) -> dict[str, Any]:
        """Return settings safe to display in Web Console (secrets masked)."""
        cfg = self.get_all_settings()
        auth = cfg.pop("auth", {})
        for sec in ("llm", "vlm", "asr", "tts"):
            key = cfg[sec].get("api_key", "")
            cfg[sec]["has_api_key"] = bool(key)
            cfg[sec]["api_key_masked"] = mask_secret(key)
            cfg[sec]["api_key"] = ""
        cfg["auth"] = {
            "initialized": bool(auth.get("initialized")),
            "has_legacy_token": bool(auth.get("legacy_gateway_token")),
            "legacy_token_masked": mask_secret(auth.get("legacy_gateway_token", "")),
        }
        return cfg

    # ==================== Auth Helpers ====================

    def is_initialized(self) -> bool:
        return bool(self.get_section("auth").get("initialized"))

    def get_session_secret(self) -> str:
        return str(self.get_section("auth").get("session_secret", ""))

    def set_admin_password(self, password: str) -> None:
        if len(password) < 6:
            raise ValueError("控制台密码至少需要 6 位")
        pw_hash, salt = hash_password(password)
        with self._lock, self._connect() as conn:
            auth = self.get_section("auth")
            auth["initialized"] = True
            auth["password_hash"] = pw_hash
            auth["password_salt"] = salt
            if not auth.get("session_secret"):
                auth["session_secret"] = secrets.token_hex(32)
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES('auth', ?, ?)",
                (json.dumps(auth, ensure_ascii=False), time.time()),
            )

    def verify_admin_password(self, password: str) -> bool:
        auth = self.get_section("auth")
        return verify_password(password, auth.get("password_hash", ""), auth.get("password_salt", ""))

    def set_legacy_gateway_token(self, token: str) -> None:
        with self._lock, self._connect() as conn:
            auth = self.get_section("auth")
            auth["legacy_gateway_token"] = token.strip()
            conn.execute(
                "INSERT OR REPLACE INTO settings(key, value, updated_at) VALUES('auth', ?, ?)",
                (json.dumps(auth, ensure_ascii=False), time.time()),
            )

    def get_legacy_gateway_token(self) -> str:
        return str(self.get_section("auth").get("legacy_gateway_token", ""))

    # ==================== Device Registry & Xiaozhi-Style 6-Digit Activation ====================

    def verify_device_token(self, raw_token: str) -> Optional[dict[str, Any]]:
        """Validate a device bearer token. Returns device record or synthetic legacy dict."""
        if not raw_token:
            return None
        legacy = self.get_legacy_gateway_token()
        if legacy and len(legacy) >= 16 and secrets.compare_digest(raw_token, legacy):
            return {"device_id": "legacy", "name": "兼容设备 (Legacy)", "legacy": True}

        th = hash_token(raw_token)
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE token_hash = ?", (th,)).fetchone()
            if not row:
                return None
            return self._row_to_device(row)

    def get_device(self, device_id: str) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            return self._row_to_device(row) if row else None

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM devices ORDER BY bound_at DESC").fetchall()
            return [self._row_to_device(r) for r in rows]

    def touch_device(self, device_id: str, ip: str = "", firmware_version: str = "", board: str = "") -> None:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT device_id FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if not row:
                return
            updates = ["last_seen = ?"]
            params: list[Any] = [time.time()]
            if ip:
                updates.append("last_ip = ?")
                params.append(ip)
            if firmware_version:
                updates.append("firmware_version = ?")
                params.append(firmware_version)
            if board:
                updates.append("board = ?")
                params.append(board)
            params.append(device_id)
            conn.execute(f"UPDATE devices SET {', '.join(updates)} WHERE device_id = ?", params)

    def update_device_meta(self, device_id: str, name: Optional[str] = None, config_patch: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            if not row:
                return None
            new_name = (name.strip()[:40] if isinstance(name, str) and name.strip() else row["name"])
            cfg = json.loads(row["config_json"] or "{}")
            if isinstance(config_patch, dict):
                cfg.update(config_patch)
            conn.execute(
                "UPDATE devices SET name = ?, config_json = ? WHERE device_id = ?",
                (new_name, json.dumps(cfg, ensure_ascii=False), device_id),
            )
            updated = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
            return self._row_to_device(updated) if updated else None

    def delete_device(self, device_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))
            conn.execute("DELETE FROM activations WHERE device_id = ?", (device_id,))
            return cur.rowcount > 0

    def get_or_create_activation(
        self,
        device_id: str,
        client_id: str = "",
        board: str = "esp32-s3-devkitc-1",
        firmware_version: str = "0.5.0",
        ttl_seconds: int = 600,
    ) -> dict[str, Any]:
        """Return an active 6-digit activation code for an unbound device, or deliver one-time token once claimed."""
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM activations WHERE expires_at < ?", (now,))
            existing = conn.execute(
                "SELECT * FROM activations WHERE device_id = ? ORDER BY created_at DESC LIMIT 1",
                (device_id,),
            ).fetchone()
            if existing:
                return dict(existing)

            for _ in range(20):
                code = generate_activation_code()
                clash = conn.execute("SELECT 1 FROM activations WHERE code = ?", (code,)).fetchone()
                if not clash:
                    break
            challenge = secrets.token_hex(16)
            conn.execute(
                """
                INSERT INTO activations(code, device_id, client_id, challenge, board, firmware_version, created_at, expires_at, status, pending_token)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, 'pending', '')
                """,
                (code, device_id, client_id, challenge, board, firmware_version, now, now + ttl_seconds),
            )
            row = conn.execute("SELECT * FROM activations WHERE code = ?", (code,)).fetchone()
            return dict(row)

    def claim_activation_code(self, code: str, device_name: str = "桌面智能屏") -> dict[str, Any]:
        """Called by user in Web Console: verify 6-digit code, bind device, and stage one-time device_token."""
        clean_code = "".join(ch for ch in str(code or "") if ch.isdigit())
        if len(clean_code) != 6:
            raise ValueError("请输入 6 位数字激活码")
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM activations WHERE expires_at < ?", (now,))
            act = conn.execute("SELECT * FROM activations WHERE code = ?", (clean_code,)).fetchone()
            if not act:
                raise ValueError("激活码不存在或已过期，请查看设备屏幕上的最新验证码")
            if act["status"] == "claimed":
                dev = self.get_device(act["device_id"])
                if dev:
                    return dev

            raw_token = generate_device_token()
            token_h = hash_token(raw_token)
            clean_mac = act["device_id"].replace(":", "").upper()
            clean_name = (device_name or "").strip()[:40] or f"桌面屏-{clean_mac[-4:]}"
            default_dev_cfg = {
                "volume": 60,
                "brightness": 220,
                "auto_carousel": True,
                "pet_theme": "capylulu",
                "night_auto_theme": False,
            }
            conn.execute(
                """
                INSERT INTO devices(device_id, client_id, name, token_hash, board, firmware_version, bound_at, last_seen, last_ip, config_json)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, '', ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    client_id=excluded.client_id,
                    name=excluded.name,
                    token_hash=excluded.token_hash,
                    board=excluded.board,
                    firmware_version=excluded.firmware_version,
                    bound_at=excluded.bound_at,
                    last_seen=excluded.last_seen
                """,
                (
                    act["device_id"],
                    act["client_id"],
                    clean_name,
                    token_h,
                    act["board"],
                    act["firmware_version"],
                    now,
                    now,
                    json.dumps(default_dev_cfg, ensure_ascii=False),
                ),
            )
            conn.execute(
                "UPDATE activations SET status = 'claimed', pending_token = ?, expires_at = ? WHERE code = ?",
                (raw_token, now + 180, clean_code),
            )
            dev_row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (act["device_id"],)).fetchone()
            return self._row_to_device(dev_row)

    def consume_claimed_token(self, device_id: str, challenge: str = "") -> Optional[str]:
        """Deliver one-time token to the newly bound ESP32 on its next /api/ota poll and clear pending_token."""
        now = time.time()
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT * FROM activations
                WHERE device_id = ? AND status = 'claimed' AND pending_token != '' AND expires_at >= ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (device_id, now),
            ).fetchone()
            if not row:
                return None
            if challenge and row["challenge"] and not secrets.compare_digest(challenge, row["challenge"]):
                return None
            token = row["pending_token"]
            conn.execute("DELETE FROM activations WHERE code = ?", (row["code"],))
            return token

    def list_pending_activations(self) -> list[dict[str, Any]]:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM activations WHERE expires_at < ?", (now,))
            rows = conn.execute(
                "SELECT code, device_id, board, firmware_version, created_at, expires_at FROM activations WHERE status = 'pending' ORDER BY created_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _row_to_device(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "device_id": row["device_id"],
            "client_id": row["client_id"],
            "name": row["name"],
            "board": row["board"],
            "firmware_version": row["firmware_version"],
            "bound_at": row["bound_at"],
            "last_seen": row["last_seen"],
            "last_ip": row["last_ip"],
            "config": json.loads(row["config_json"] or "{}"),
        }

    # ==================== Custom Personas ====================

    def list_custom_personas(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM custom_personas ORDER BY updated_at DESC").fetchall()
            out = []
            for r in rows:
                item = json.loads(r["config_json"])
                item["id"] = r["id"]
                item["name"] = r["name"]
                item["badge"] = r["badge"]
                item["summary"] = r["summary"]
                item["is_custom"] = True
                out.append(item)
            return out

    def upsert_custom_persona(self, persona: dict[str, Any]) -> dict[str, Any]:
        pid = str(persona.get("id") or "").strip() or f"user_{secrets.token_hex(4)}"
        name = str(persona.get("name") or "").strip()[:30]
        if not name:
            raise ValueError("角色名称不能为空")
        badge = str(persona.get("badge") or "自定义").strip()[:12]
        summary = str(persona.get("summary") or "").strip()[:120]
        prompt = str(persona.get("prompt") or "").strip()[:1200]
        if not prompt:
            raise ValueError("角色设定提示词不能为空")
        record = {
            "id": pid,
            "name": name,
            "badge": badge,
            "summary": summary or prompt[:40],
            "prompt": prompt,
            "recommended_voice": str(persona.get("recommended_voice") or "zh-CN-XiaoxiaoNeural"),
            "recommended_rate": int(persona.get("recommended_rate", 0)),
            "recommended_pitch": int(persona.get("recommended_pitch", 0)),
            "temperature": float(persona.get("temperature", 0.65)),
            "greeting": str(persona.get("greeting") or f"你好，我是{name}，有什么可以帮你？")[:120],
            "preview": str(persona.get("preview") or f"你好呀，我是{name}，以后就由我来陪你啦。")[:160],
            "behavior": str(persona.get("behavior") or "自然流畅地按角色设定回应。")[:240],
            "positioning": summary or name,
            "priority": "忠实遵循用户定义的角色语气，同时保证事实和工具结果准确。",
            "example_user": "我今天好累",
            "example_reply": str(persona.get("preview") or "辛苦啦，先休息一会儿吧。")[:120],
            "time_reply": "{value}。",
            "date_reply": "{value}。",
            "scene_examples": [],
            "is_custom": True,
        }
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO custom_personas(id, name, badge, summary, config_json, updated_at)
                VALUES(?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name=excluded.name,
                    badge=excluded.badge,
                    summary=excluded.summary,
                    config_json=excluded.config_json,
                    updated_at=excluded.updated_at
                """,
                (pid, name, badge, record["summary"], json.dumps(record, ensure_ascii=False), time.time()),
            )
        return record

    def delete_custom_persona(self, persona_id: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM custom_personas WHERE id = ?", (persona_id,))
            return cur.rowcount > 0

    # ==================== Schedules ====================

    def list_schedules(self, device_id: str = "default") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, device_id, text, done, created_at FROM schedules WHERE device_id = ? ORDER BY done ASC, text ASC, id ASC",
                (device_id,),
            ).fetchall()
            return [{"id": r["id"], "text": r["text"], "done": bool(r["done"]), "created_at": r["created_at"]} for r in rows]

    def add_schedule(self, text: str, device_id: str = "default", done: bool = False) -> dict[str, Any]:
        clean = str(text or "").strip()
        if not clean or len(clean.encode("utf-8")) > 160:
            raise ValueError("日程内容需为 1~160 UTF-8 字节")
        now = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO schedules(device_id, text, done, created_at) VALUES(?, ?, ?, ?)",
                (device_id, clean, 1 if done else 0, now),
            )
            return {"id": cur.lastrowid, "text": clean, "done": done, "created_at": now}

    def add_schedules_batch(self, items: list[str], device_id: str = "default", replace: bool = False) -> list[dict[str, Any]]:
        if len(items) > 80:
            raise ValueError("单次最多导入 80 条日程")
        cleaned = []
        for raw in items:
            t = str(raw or "").strip()
            if t and len(t.encode("utf-8")) <= 160:
                cleaned.append(t)
        now = time.time()
        with self._lock, self._connect() as conn:
            if replace:
                conn.execute("DELETE FROM schedules WHERE device_id = ?", (device_id,))
            for t in cleaned:
                conn.execute(
                    "INSERT INTO schedules(device_id, text, done, created_at) VALUES(?, ?, 0, ?)",
                    (device_id, t, now),
                )
        return self.list_schedules(device_id)

    def toggle_schedule(self, schedule_id: int, device_id: str = "default") -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT id, text, done, created_at FROM schedules WHERE id = ? AND device_id = ?",
                (schedule_id, device_id),
            ).fetchone()
            if not row:
                return None
            new_done = 0 if row["done"] else 1
            conn.execute("UPDATE schedules SET done = ? WHERE id = ?", (new_done, schedule_id))
            return {"id": row["id"], "text": row["text"], "done": bool(new_done), "created_at": row["created_at"]}

    def delete_schedule(self, schedule_id: int, device_id: str = "default") -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE id = ? AND device_id = ?", (schedule_id, device_id))
            return cur.rowcount > 0

    def clear_schedules(self, device_id: str = "default") -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM schedules WHERE device_id = ?", (device_id,))
            return cur.rowcount

    # ==================== Firmware Releases ====================

    def register_firmware(
        self,
        version: str,
        board: str,
        filename: str,
        sha256: str,
        size_bytes: int,
        notes: str = "",
    ) -> dict[str, Any]:
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE firmware_releases SET is_active = 0 WHERE board = ?", (board,))
            cur = conn.execute(
                """
                INSERT INTO firmware_releases(version, board, filename, sha256, size_bytes, notes, uploaded_at, is_active)
                VALUES(?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (version, board, filename, sha256, size_bytes, notes, now),
            )
            row = conn.execute("SELECT * FROM firmware_releases WHERE id = ?", (cur.lastrowid,)).fetchone()
            return dict(row)

    def get_latest_firmware(self, board: str = "esp32-s3-devkitc-1") -> Optional[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM firmware_releases WHERE board = ? AND is_active = 1 ORDER BY uploaded_at DESC LIMIT 1",
                (board,),
            ).fetchone()
            return dict(row) if row else None

    def list_firmwares(self) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM firmware_releases ORDER BY uploaded_at DESC LIMIT 20").fetchall()
            return [dict(r) for r in rows]
