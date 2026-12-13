"""Xiaozhi-compatible OTA bootstrap, 6-digit activation flow, and HTTP firmware distribution."""
from __future__ import annotations

import hashlib
import pathlib
import re
import time
from typing import Any, Optional

from core.storage import ConfigStore, DEFAULT_DATA_DIR


def parse_semver(version: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", str(version or "0.0.0"))]
    while len(nums) < 3:
        nums.append(0)
    return tuple(nums[:4])


def is_newer_version(candidate: str, current: str) -> bool:
    return parse_semver(candidate) > parse_semver(current)


class OtaService:
    def __init__(self, store: ConfigStore, firmware_dir: Optional[pathlib.Path] = None):
        self.store = store
        self.firmware_dir = firmware_dir or (store.db_path.parent / "firmware")
        self.firmware_dir.mkdir(parents=True, exist_ok=True)

    def handle_ota_bootstrap(
        self,
        device_id: str,
        client_id: str,
        firmware_version: str,
        board: str,
        bearer_token: str,
        challenge: str,
        server_base_url: str,
        remote_ip: str = "",
    ) -> dict[str, Any]:
        """Handle Xiaozhi-style POST /api/ota bootstrap request from an ESP32 device."""
        clean_dev_id = re.sub(r"[^0-9A-Za-z:_-]", "", str(device_id or "").strip())[:48]
        if not clean_dev_id:
            raise ValueError("missing Device-Id")

        base_http = server_base_url.rstrip("/")
        ws_base = re.sub(r"^https://", "wss://", re.sub(r"^http://", "ws://", base_http))
        now = int(time.time())
        settings = self.store.get_all_settings()

        # Check latest firmware for this board
        latest_fw = self.store.get_latest_firmware(board)
        fw_payload: dict[str, Any] = {
            "version": firmware_version,
            "url": "",
            "force": False,
        }
        if latest_fw and is_newer_version(latest_fw["version"], firmware_version):
            fw_payload = {
                "version": latest_fw["version"],
                "url": f"{base_http}/api/firmware/download/{latest_fw['filename']}",
                "sha256": latest_fw["sha256"],
                "size": latest_fw["size_bytes"],
                "notes": latest_fw["notes"],
                "force": False,
            }

        # Case 1: Device already has a valid bound token
        verified_dev = self.store.verify_device_token(bearer_token) if bearer_token else None
        if verified_dev and (verified_dev.get("legacy") or verified_dev.get("device_id") == clean_dev_id):
            if not verified_dev.get("legacy"):
                self.store.touch_device(clean_dev_id, ip=remote_ip, firmware_version=firmware_version, board=board)
                verified_dev = self.store.get_device(clean_dev_id) or verified_dev
            dev_cfg = verified_dev.get("config", {}) if isinstance(verified_dev, dict) else {}
            return {
                "status": "bound",
                "server_time": {"timestamp": now, "timezone_offset": 28800},
                "websocket": {
                    "url": f"{ws_base}/ws/v1/",
                    "token": bearer_token,
                },
                "firmware": fw_payload,
                "config": self._build_device_sync_config(settings, dev_cfg),
            }

        # Case 2: Device just got bound via 6-digit code in Web Console -> deliver one-time token!
        claimed_token = self.store.consume_claimed_token(clean_dev_id, challenge=challenge)
        if claimed_token:
            self.store.touch_device(clean_dev_id, ip=remote_ip, firmware_version=firmware_version, board=board)
            dev = self.store.get_device(clean_dev_id) or {}
            return {
                "status": "activated",
                "server_time": {"timestamp": now, "timezone_offset": 28800},
                "device_token": claimed_token,
                "websocket": {
                    "url": f"{ws_base}/ws/v1/",
                    "token": claimed_token,
                },
                "firmware": fw_payload,
                "config": self._build_device_sync_config(settings, dev.get("config", {})),
            }

        # Case 3: Unbound device -> issue/reuse 6-digit activation code
        act = self.store.get_or_create_activation(
            device_id=clean_dev_id,
            client_id=client_id,
            board=board,
            firmware_version=firmware_version,
        )
        code = act["code"]
        return {
            "status": "pending_activation",
            "server_time": {"timestamp": now, "timezone_offset": 28800},
            "activation": {
                "code": code,
                "challenge": act["challenge"],
                "message": f"请打开控制台输入激活码 {code} 绑定设备",
                "console_url": base_http,
                "activate_url": f"{base_http}/#activate={code}",
                "expires_in": max(1, int(act["expires_at"] - time.time())),
            },
            "firmware": fw_payload,
        }

    def _build_device_sync_config(self, settings: dict[str, Any], dev_cfg: dict[str, Any]) -> dict[str, Any]:
        weather = settings.get("weather", {})
        assistant = settings.get("assistant", {})
        return {
            "city_name": weather.get("city_name", "北京"),
            "latitude": weather.get("latitude", 39.9042),
            "longitude": weather.get("longitude", 116.4074),
            "volume": int(dev_cfg.get("volume", 60)),
            "brightness": int(dev_cfg.get("brightness", 220)),
            "auto_carousel": bool(dev_cfg.get("auto_carousel", True)),
            "wake_words": list(assistant.get("wake_words", ["噜噜", "小智"])),
        }

    def save_uploaded_firmware(
        self,
        binary_data: bytes,
        version: str,
        board: str = "esp32-s3-devkitc-1",
        notes: str = "",
    ) -> dict[str, Any]:
        if not binary_data or len(binary_data) < 4096:
            raise ValueError("固件文件过小或为空")
        if len(binary_data) > 4 * 1024 * 1024:
            raise ValueError("固件超过单 OTA 分区最大限制 (4MB)")
        # Standard ESP32 application image starts with magic byte 0xE9
        if binary_data[0] != 0xE9:
            raise ValueError("无效的 ESP32 固件二进制文件（缺少 0xE9 镜像头）")

        clean_ver = re.sub(r"[^0-9A-Za-z._-]", "", version.strip())[:32]
        if not clean_ver:
            raise ValueError("请填写有效的固件版本号，例如 0.7.7")
        clean_board = re.sub(r"[^0-9A-Za-z._-]", "", board.strip())[:48] or "esp32-s3-devkitc-1"
        digest = hashlib.sha256(binary_data).hexdigest()
        filename = f"smartdesk_{clean_board}_{clean_ver}_{digest[:8]}.bin"
        dest = self.firmware_dir / filename
        dest.write_bytes(binary_data)
        return self.store.register_firmware(
            version=clean_ver,
            board=clean_board,
            filename=filename,
            sha256=digest,
            size_bytes=len(binary_data),
            notes=notes.strip()[:300],
        )

    def resolve_firmware_file(self, filename: str) -> Optional[pathlib.Path]:
        if not filename or "/" in filename or "\\" in filename or ".." in filename:
            return None
        path = (self.firmware_dir / filename).resolve()
        if path.parent != self.firmware_dir.resolve() or not path.is_file():
            return None
        return path
