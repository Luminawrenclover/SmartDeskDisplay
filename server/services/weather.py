"""Server-side weather fetcher and city search (pushes compact JSON to ESP32 over WebSocket)."""
from __future__ import annotations

import asyncio
import logging
import math
import re
import time
from typing import Any, Optional

import aiohttp

from providers.registry import build_ssl_context

logger = logging.getLogger("SmartDesk.Weather")

_CJK_RE = re.compile(r"[\u4e00-\u9fff]")

# 覆盖全国省会/直辖市/主要地级市/热门县级市/港澳台与常见海外城市，确保中文搜索精准零噪声
FALLBACK_CITIES: list[dict[str, Any]] = [
    {"name": "北京", "admin": "北京市", "country": "中国", "latitude": 39.9042, "longitude": 116.4074},
    {"name": "上海", "admin": "上海市", "country": "中国", "latitude": 31.2304, "longitude": 121.4737},
    {"name": "广州", "admin": "广东省", "country": "中国", "latitude": 23.1291, "longitude": 113.2644},
    {"name": "深圳", "admin": "广东省", "country": "中国", "latitude": 22.5431, "longitude": 114.0579},
    {"name": "杭州", "admin": "浙江省", "country": "中国", "latitude": 30.2741, "longitude": 120.1551},
    {"name": "南京", "admin": "江苏省", "country": "中国", "latitude": 32.0603, "longitude": 118.7969},
    {"name": "苏州", "admin": "江苏省", "country": "中国", "latitude": 31.2990, "longitude": 120.5853},
    {"name": "成都", "admin": "四川省", "country": "中国", "latitude": 30.5728, "longitude": 104.0668},
    {"name": "重庆", "admin": "重庆市", "country": "中国", "latitude": 29.5630, "longitude": 106.5516},
    {"name": "武汉", "admin": "湖北省", "country": "中国", "latitude": 30.5928, "longitude": 114.3055},
    {"name": "西安", "admin": "陕西省", "country": "中国", "latitude": 34.3416, "longitude": 108.9398},
    {"name": "长沙", "admin": "湖南省", "country": "中国", "latitude": 28.2282, "longitude": 112.9388},
    {"name": "天津", "admin": "天津市", "country": "中国", "latitude": 39.3434, "longitude": 117.3616},
    {"name": "青岛", "admin": "山东省", "country": "中国", "latitude": 36.0671, "longitude": 120.3826},
    {"name": "厦门", "admin": "福建省", "country": "中国", "latitude": 24.4798, "longitude": 118.0894},
    {"name": "福州", "admin": "福建省", "country": "中国", "latitude": 26.0745, "longitude": 119.2965},
    {"name": "合肥", "admin": "安徽省", "country": "中国", "latitude": 31.8206, "longitude": 117.2272},
    {"name": "郑州", "admin": "河南省", "country": "中国", "latitude": 34.7466, "longitude": 113.6253},
    {"name": "济南", "admin": "山东省", "country": "中国", "latitude": 36.6512, "longitude": 117.1201},
    {"name": "宁波", "admin": "浙江省", "country": "中国", "latitude": 29.8683, "longitude": 121.5440},
    {"name": "沈阳", "admin": "辽宁省", "country": "中国", "latitude": 41.8057, "longitude": 123.4315},
    {"name": "大连", "admin": "辽宁省", "country": "中国", "latitude": 38.9140, "longitude": 121.6147},
    {"name": "哈尔滨", "admin": "黑龙江省", "country": "中国", "latitude": 45.8038, "longitude": 126.5349},
    {"name": "长春", "admin": "吉林省", "country": "中国", "latitude": 43.8171, "longitude": 125.3235},
    {"name": "昆明", "admin": "云南省", "country": "中国", "latitude": 25.0389, "longitude": 102.7183},
    {"name": "石家庄", "admin": "河北省", "country": "中国", "latitude": 38.0428, "longitude": 114.5149},
    {"name": "太原", "admin": "山西省", "country": "中国", "latitude": 37.8706, "longitude": 112.5489},
    {"name": "呼和浩特", "admin": "内蒙古", "country": "中国", "latitude": 40.8426, "longitude": 111.7492},
    {"name": "南昌", "admin": "江西省", "country": "中国", "latitude": 28.6820, "longitude": 115.8579},
    {"name": "南宁", "admin": "广西", "country": "中国", "latitude": 22.8170, "longitude": 108.3665},
    {"name": "海口", "admin": "海南省", "country": "中国", "latitude": 20.0440, "longitude": 110.1999},
    {"name": "三亚", "admin": "海南省", "country": "中国", "latitude": 18.2528, "longitude": 109.5119},
    {"name": "贵阳", "admin": "贵州省", "country": "中国", "latitude": 26.6470, "longitude": 106.6302},
    {"name": "拉萨", "admin": "西藏", "country": "中国", "latitude": 29.6500, "longitude": 91.1000},
    {"name": "兰州", "admin": "甘肃省", "country": "中国", "latitude": 36.0611, "longitude": 103.8343},
    {"name": "西宁", "admin": "青海省", "country": "中国", "latitude": 36.6171, "longitude": 101.7782},
    {"name": "银川", "admin": "宁夏", "country": "中国", "latitude": 38.4872, "longitude": 106.2309},
    {"name": "乌鲁木齐", "admin": "新疆", "country": "中国", "latitude": 43.8256, "longitude": 87.6168},
    {"name": "无锡", "admin": "江苏省", "country": "中国", "latitude": 31.4912, "longitude": 120.3119},
    {"name": "常州", "admin": "江苏省", "country": "中国", "latitude": 31.8112, "longitude": 119.9741},
    {"name": "南通", "admin": "江苏省", "country": "中国", "latitude": 31.9802, "longitude": 120.8943},
    {"name": "扬州", "admin": "江苏省", "country": "中国", "latitude": 32.3942, "longitude": 119.4129},
    {"name": "徐州", "admin": "江苏省", "country": "中国", "latitude": 34.2044, "longitude": 117.2859},
    {"name": "昆山", "admin": "江苏省", "country": "中国", "latitude": 31.3856, "longitude": 120.9807},
    {"name": "温州", "admin": "浙江省", "country": "中国", "latitude": 27.9943, "longitude": 120.6994},
    {"name": "嘉兴", "admin": "浙江省", "country": "中国", "latitude": 30.7461, "longitude": 120.7555},
    {"name": "绍兴", "admin": "浙江省", "country": "中国", "latitude": 30.0024, "longitude": 120.5820},
    {"name": "金华", "admin": "浙江省", "country": "中国", "latitude": 29.0789, "longitude": 119.6474},
    {"name": "台州", "admin": "浙江省", "country": "中国", "latitude": 28.6564, "longitude": 121.4208},
    {"name": "义乌", "admin": "浙江省", "country": "中国", "latitude": 29.3069, "longitude": 120.0750},
    {"name": "佛山", "admin": "广东省", "country": "中国", "latitude": 23.0215, "longitude": 113.1214},
    {"name": "东莞", "admin": "广东省", "country": "中国", "latitude": 23.0207, "longitude": 113.7518},
    {"name": "珠海", "admin": "广东省", "country": "中国", "latitude": 22.2710, "longitude": 113.5767},
    {"name": "惠州", "admin": "广东省", "country": "中国", "latitude": 23.1115, "longitude": 114.4162},
    {"name": "中山", "admin": "广东省", "country": "中国", "latitude": 22.5176, "longitude": 113.3928},
    {"name": "汕头", "admin": "广东省", "country": "中国", "latitude": 23.3541, "longitude": 116.6819},
    {"name": "江门", "admin": "广东省", "country": "中国", "latitude": 22.5787, "longitude": 113.0819},
    {"name": "湛江", "admin": "广东省", "country": "中国", "latitude": 21.2707, "longitude": 110.3594},
    {"name": "泉州", "admin": "福建省", "country": "中国", "latitude": 24.8741, "longitude": 118.6757},
    {"name": "烟台", "admin": "山东省", "country": "中国", "latitude": 37.4638, "longitude": 121.4479},
    {"name": "潍坊", "admin": "山东省", "country": "中国", "latitude": 36.7067, "longitude": 119.1618},
    {"name": "威海", "admin": "山东省", "country": "中国", "latitude": 37.5131, "longitude": 122.1204},
    {"name": "洛阳", "admin": "河南省", "country": "中国", "latitude": 34.6197, "longitude": 112.4540},
    {"name": "芜湖", "admin": "安徽省", "country": "中国", "latitude": 31.3529, "longitude": 118.4329},
    {"name": "宜昌", "admin": "湖北省", "country": "中国", "latitude": 30.6919, "longitude": 111.2865},
    {"name": "襄阳", "admin": "湖北省", "country": "中国", "latitude": 32.0090, "longitude": 112.1224},
    {"name": "桂林", "admin": "广西", "country": "中国", "latitude": 25.2736, "longitude": 110.2900},
    {"name": "大理", "admin": "云南省", "country": "中国", "latitude": 25.6065, "longitude": 100.2676},
    {"name": "丽江", "admin": "云南省", "country": "中国", "latitude": 26.8550, "longitude": 100.2278},
    {"name": "绵阳", "admin": "四川省", "country": "中国", "latitude": 31.4675, "longitude": 104.6791},
    {"name": "保定", "admin": "河北省", "country": "中国", "latitude": 38.8739, "longitude": 115.4646},
    {"name": "唐山", "admin": "河北省", "country": "中国", "latitude": 39.6309, "longitude": 118.1802},
    {"name": "秦皇岛", "admin": "河北省", "country": "中国", "latitude": 39.9354, "longitude": 119.6005},
    {"name": "台北", "admin": "台湾", "country": "中国", "latitude": 25.0330, "longitude": 121.5654},
    {"name": "高雄", "admin": "台湾", "country": "中国", "latitude": 22.6273, "longitude": 120.3014},
    {"name": "台中", "admin": "台湾", "country": "中国", "latitude": 24.1477, "longitude": 120.6736},
    {"name": "香港", "admin": "香港", "country": "中国", "latitude": 22.3193, "longitude": 114.1694},
    {"name": "澳门", "admin": "澳门", "country": "中国", "latitude": 22.1987, "longitude": 113.5439},
    {"name": "Tokyo", "admin": "Tokyo", "country": "Japan", "latitude": 35.6762, "longitude": 139.6503},
    {"name": "Singapore", "admin": "Singapore", "country": "Singapore", "latitude": 1.3521, "longitude": 103.8198},
    {"name": "San Francisco", "admin": "California", "country": "USA", "latitude": 37.7749, "longitude": -122.4194},
    {"name": "New York", "admin": "New York", "country": "USA", "latitude": 40.7128, "longitude": -74.0060},
    {"name": "London", "admin": "England", "country": "UK", "latitude": 51.5072, "longitude": -0.1276},
    {"name": "Sydney", "admin": "New South Wales", "country": "Australia", "latitude": -33.8688, "longitude": 151.2093},
    {"name": "Seoul", "admin": "Seoul", "country": "South Korea", "latitude": 37.5665, "longitude": 126.9780},
]

_ADMIN_FEATURE_RANK = {
    "PPLC": 100,   # 首都
    "PPLA": 90,    # 省级行政中心 / 直辖市
    "PPLA2": 80,   # 地级市
    "PPLA3": 65,   # 县级市 / 区县
    "ADM1": 85,
    "ADM2": 75,
    "ADM3": 60,
    "PPLA4": 35,   # 乡镇 / 街道
    "PPL": 20,     # 普通居民点 / 村落
}

_MAJOR_FEATURE_CODES = {"PPLC", "PPLA", "PPLA2", "PPLA3", "ADM1", "ADM2", "ADM3"}


def _clean_admin(admin1: str, admin2: str, country: str, name: str) -> str:
    raw = (admin1 or "").strip()
    if " or " in raw:
        raw = raw.split(" or ")[0].strip()
    if raw in ("臺灣省", "台灣省"):
        raw = "台湾"
    if not raw:
        raw = (country or "").strip()
    a2 = (admin2 or "").strip()
    # 当地级市/区县名和城市名不同且有信息量时，保留省+市便于同名区分（如 朝阳）
    if a2 and a2 != raw and a2 != name and a2.rstrip("市") != name.rstrip("市") and country == "中国":
        return f"{raw} {a2}" if raw else a2
    if country and country not in ("中国", "China") and raw and country not in raw:
        return f"{country} · {raw}"
    return raw


def _strip_cn_suffix(text: str) -> str:
    s = (text or "").strip()
    if len(s) >= 2 and s[-1] in ("市", "省", "县", "区"):
        return s[:-1]
    return s


def weather_code_to_zh(code: int) -> str:
    if code == 0:
        return "晴天"
    if code == 1:
        return "多云"
    if code in (2, 3):
        return "阴天"
    if code in (45, 48):
        return "有雾"
    if code in (51, 53, 55):
        return "细雨"
    if code in (61, 63):
        return "小雨"
    if code == 65:
        return "大雨"
    if code in (71, 73, 75):
        return "下雪"
    if code in (80, 81, 82):
        return "阵雨"
    if code in (95, 96, 99):
        return "雷雨"
    return "晴天"


class WeatherService:
    def __init__(self) -> None:
        self._cache: Optional[dict[str, Any]] = None
        self._cache_key: Optional[tuple[float, float]] = None
        self._cache_ts: float = 0.0

    def get_cached(self) -> Optional[dict[str, Any]]:
        return dict(self._cache) if self._cache else None

    async def fetch(self, city_name: str, latitude: float, longitude: float, force: bool = False) -> Optional[dict[str, Any]]:
        key = (round(float(latitude), 3), round(float(longitude), 3))
        if not force and self._cache and self._cache_key == key and (time.time() - self._cache_ts < 900):
            return dict(self._cache)

        url = (
            f"https://api.open-meteo.com/v1/forecast?latitude={latitude}&longitude={longitude}"
            "&current=temperature_2m,relative_humidity_2m,weather_code&timezone=auto"
        )
        ssl_ctx = build_ssl_context()
        connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
        try:
            async with aiohttp.ClientSession(connector=connector) as session:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=8.0, connect=4.0)) as resp:
                    if resp.status != 200:
                        logger.warning("[WEATHER] HTTP %d", resp.status)
                        return self.get_cached()
                    data = await resp.json()
                    cur = data.get("current", {})
                    code = int(cur.get("weather_code", 0) or 0)
                    result = {
                        "city": city_name,
                        "temp": round(float(cur.get("temperature_2m", 22.0)), 1),
                        "humidity": int(cur.get("relative_humidity_2m", 60) or 60),
                        "code": code,
                        "text": weather_code_to_zh(code),
                        "valid": True,
                        "updated_at": int(time.time()),
                    }
                    self._cache = result
                    self._cache_key = key
                    self._cache_ts = time.time()
                    return dict(result)
        except Exception as exc:
            logger.warning("[WEATHER] 获取天气失败: %s", exc)
            return self.get_cached()

    async def _query_open_meteo(self, session: aiohttp.ClientSession, name: str) -> list[dict[str, Any]]:
        url = "https://geocoding-api.open-meteo.com/v1/search"
        params = {"name": name, "count": "15", "language": "zh", "format": "json"}
        try:
            async with session.get(url, params=params, timeout=aiohttp.ClientTimeout(total=5.0)) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    return list(data.get("results") or [])
        except Exception:
            pass
        return []

    async def search_cities(self, query: str) -> list[dict[str, Any]]:
        q = (query or "").strip()
        if not q:
            return FALLBACK_CITIES[:12]

        q_lower = q.lower()
        q_bare = _strip_cn_suffix(q)
        q_bare_lower = q_bare.lower()

        # 1) 本地精选城市表匹配（零延迟、无同名小村落污染）
        candidates: list[dict[str, Any]] = []
        has_exact_builtin = False
        for c in FALLBACK_CITIES:
            cname = c["name"]
            cadmin = c["admin"]
            if (
                q_lower in cname.lower()
                or q_bare_lower in cname.lower()
                or q_lower in cadmin.lower()
                or cname.lower() == q_bare_lower
            ):
                exact = cname.lower() in (q_lower, q_bare_lower)
                if exact:
                    has_exact_builtin = True
                candidates.append(
                    {
                        "name": cname,
                        "admin": cadmin,
                        "country": c["country"],
                        "latitude": c["latitude"],
                        "longitude": c["longitude"],
                        "_score": 500 if exact else 260,
                        "_major": True,
                        "_builtin": True,
                    }
                )

        # 若已精确命中内置精选中文城市（如「杭州」「海口」「深圳」），直接返回零延迟无噪声结果
        if has_exact_builtin and _CJK_RE.search(q):
            exact_only = [c for c in candidates if c["_score"] >= 500]
            return [
                {
                    "name": c["name"],
                    "admin": c["admin"],
                    "country": c["country"],
                    "latitude": c["latitude"],
                    "longitude": c["longitude"],
                }
                for c in exact_only[:8]
            ]

        # 2) 远程 Open-Meteo GeoNames 搜索（支持县级市/海外城市；对中文自动补搜 "市" 避开 GeoNames 同名村落坑）
        queries = [q]
        if _CJK_RE.search(q):
            if not q.endswith(("市", "区", "县", "省", "镇")):
                queries.append(q + "市")
            elif q.endswith("市") and len(q) >= 2:
                queries.append(q[:-1])

        remote_raw: list[dict[str, Any]] = []
        ssl_ctx = build_ssl_context()
        connector = aiohttp.TCPConnector(ssl=ssl_ctx) if ssl_ctx else None
        try:
            async with aiohttp.ClientSession(connector=connector) as session:
                batches = await asyncio.gather(*(self._query_open_meteo(session, term) for term in queries))
                for batch in batches:
                    remote_raw.extend(batch)
        except Exception:
            pass

        for item in remote_raw:
            fcode = str(item.get("feature_code") or "")
            # 过滤山峰(MT)、岛屿(ISL)、直升机坪(AIRH)、公园(PRK)等非居民地条目
            if not (fcode.startswith("PPL") or fcode.startswith("ADM")):
                continue
            lat = item.get("latitude")
            lon = item.get("longitude")
            if lat is None or lon is None:
                continue

            name = str(item.get("name") or q).strip()
            pop = int(item.get("population") or 0)
            country = str(item.get("country") or "").strip()
            admin1 = str(item.get("admin1") or "").strip()
            admin2 = str(item.get("admin2") or "").strip()

            is_major = (fcode in _MAJOR_FEATURE_CODES) or (pop >= 50000)
            name_bare = _strip_cn_suffix(name).lower()
            exact = name.lower() in (q_lower, q_bare_lower) or name_bare == q_bare_lower

            base_rank = _ADMIN_FEATURE_RANK.get(fcode, 10)
            pop_bonus = int(math.log10(pop + 1) * 18) if pop > 0 else 0
            exact_bonus = 60 if exact else 0
            cn_bonus = 25 if (_CJK_RE.search(q) and country == "中国") else 0

            candidates.append(
                {
                    "name": name,
                    "admin": _clean_admin(admin1, admin2, country, name),
                    "country": country,
                    "latitude": round(float(lat), 4),
                    "longitude": round(float(lon), 4),
                    "_score": base_rank + pop_bonus + exact_bonus + cn_bonus,
                    "_major": is_major,
                    "_builtin": False,
                }
            )

        # 3) 当已命中正规城市/行政中心时，过滤掉同名无人口小村落（如「杭州 · 四川甘孜」）
        has_major = any(c["_major"] for c in candidates)
        if has_major:
            filtered = [c for c in candidates if c["_major"]]
        else:
            filtered = candidates

        # 若内置精选城市已经精确命中（如搜索「杭州」「北京」「上海」），且远程只有更低级的同名地名，只保留同级及以上正规城市
        if has_exact_builtin:
            filtered = [c for c in filtered if c["_builtin"] or c["_score"] >= 220]

        filtered.sort(key=lambda x: x["_score"], reverse=True)

        # 4) 按经纬度近似距离与规范名称去重（避免「杭州」和「杭州市」或本地+远程重复出现）
        deduped: list[dict[str, Any]] = []
        for c in filtered:
            c_key = (_strip_cn_suffix(c["name"]).lower(), c["admin"].split()[0] if c["admin"] else "")
            is_dup = False
            for existing in deduped:
                e_key = (_strip_cn_suffix(existing["name"]).lower(), existing["admin"].split()[0] if existing["admin"] else "")
                dist_deg = abs(c["latitude"] - existing["latitude"]) + abs(c["longitude"] - existing["longitude"])
                if dist_deg < 0.35 or c_key == e_key:
                    is_dup = True
                    break
            if not is_dup:
                deduped.append(
                    {
                        "name": c["name"],
                        "admin": c["admin"],
                        "country": c["country"],
                        "latitude": c["latitude"],
                        "longitude": c["longitude"],
                    }
                )
            if len(deduped) >= 8:
                break

        return deduped
