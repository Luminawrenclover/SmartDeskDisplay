"""Grid-guided high-precision roster image slicer and stdlib .xlsx/.csv extractor."""
from __future__ import annotations

import asyncio
import base64
import csv
import datetime as dt
import io
import json
import logging
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any, Callable, Optional

import aiohttp
from PIL import Image, ImageDraw

logger = logging.getLogger("SmartDesk.GridRoster")

_DATA_URL_RE = re.compile(r"^data:image/[^;]+;base64,(.+)$", re.DOTALL)
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


def decode_data_url_image(image_url: str) -> Optional[Image.Image]:
    m = _DATA_URL_RE.match((image_url or "").strip())
    if not m:
        return None
    try:
        raw = base64.b64decode(m.group(1))
        return Image.open(io.BytesIO(raw)).convert("RGB")
    except Exception:
        return None


def encode_png_data_url(im: Image.Image) -> str:
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _cluster_peaks(scores: list[tuple[int, int]], thresh: float, min_gap: int = 6) -> list[int]:
    peaks: list[tuple[int, int]] = []
    n = len(scores)
    for i, (pos, cnt) in enumerate(scores):
        if cnt < thresh:
            continue
        lo, hi = max(0, i - 2), min(n, i + 3)
        if cnt >= max(s[1] for s in scores[lo:hi]):
            if not peaks or pos - peaks[-1][0] >= min_gap:
                peaks.append((pos, cnt))
            elif cnt > peaks[-1][1]:
                peaks[-1] = (pos, cnt)
    return [p for p, _ in peaks]


def detect_table_grid(im: Image.Image) -> tuple[list[int], list[int]]:
    """Detect horizontal row lines (ys) and vertical column lines (xs) in pure Pillow."""
    orig_w, orig_h = im.size
    scale_down = 1.0
    work = im
    if orig_w > 2000:
        scale_down = 2000.0 / orig_w
        work = im.resize((int(orig_w * scale_down), max(1, int(orig_h * scale_down))), Image.Resampling.BILINEAR)

    gray = work.convert("L")
    w, h = gray.size
    if w < 200 or h < 120:
        return [], []
    px = gray.load()

    h_scores = [
        (
            y,
            sum(
                1
                for x in range(w)
                if px[x, y] < 220
                and (px[x, y] < px[x, y - 1] - 6 or px[x, y] < px[x, y + 1] - 6 or px[x, y] < 120)
            ),
        )
        for y in range(1, h - 1)
    ]
    min_row_gap = max(6, int(h * 0.008))
    ys_work = _cluster_peaks(h_scores, w * 0.42, min_gap=min_row_gap)
    if len(ys_work) < 7:
        return [], []

    y0, y1 = ys_work[0], ys_work[-1]
    th = max(1, y1 - y0)
    v_scores = [
        (
            x,
            sum(
                1
                for y in range(y0, y1)
                if px[x, y] < 220
                and (px[x, y] < px[x - 1, y] - 6 or px[x, y] < px[x + 1, y] - 6 or px[x, y] < 120)
            ),
        )
        for x in range(1, w - 1)
    ]
    min_col_gap = max(10, int(w * 0.01))
    xs_work = _cluster_peaks(v_scores, th * 0.50, min_gap=min_col_gap)
    if len(xs_work) < 7:
        return [], []

    if scale_down != 1.0:
        inv = 1.0 / scale_down
        ys = [min(orig_h - 1, int(round(y * inv))) for y in ys_work]
        xs = [min(orig_w - 1, int(round(x * inv))) for x in xs_work]
    else:
        ys = ys_work
        xs = xs_work
    return ys, xs


def _build_col_bands(xs: list[int], width: int) -> list[tuple[int, int]]:
    """Convert vertical line coordinates into ordered (x0, x1) column bands, excluding right sidebars."""
    edges = list(xs)
    if edges[0] > 8:
        edges.insert(0, 0)
    bands = [(edges[i], edges[i + 1]) for i in range(len(edges) - 1) if edges[i + 1] - edges[i] >= 8]
    if len(bands) < 6:
        return bands
    # Estimate typical date column width from the right half of bands
    widths = sorted(x1 - x0 for x0, x1 in bands[2:])
    med_w = widths[len(widths) // 2] if widths else 30
    # Drop trailing wide text-note sidebars (> 2.4x median column width)
    while len(bands) > 6 and (bands[-1][1] - bands[-1][0]) > max(med_w * 2.4, 80):
        bands.pop()
    return bands


def analyze_cell_ink(im: Image.Image, x0: int, y0: int, x1: int, y1: int) -> tuple[bool, str]:
    """Detect whether a grid cell contains text ink and whether the ink is predominantly red or dark."""
    pad_x = max(1, min(3, (x1 - x0) // 10))
    pad_y = max(1, min(2, (y1 - y0) // 6))
    ix0, iy0, ix1, iy1 = x0 + pad_x, y0 + pad_y, x1 - pad_x, y1 - pad_y
    if ix1 <= ix0 + 2 or iy1 <= iy0 + 2:
        return False, ""
    crop = im.crop((ix0, iy0, ix1, iy1))
    pixels = list(crop.getdata())
    w, h = crop.size
    border = []
    for x in range(w):
        border.append(pixels[x])
        border.append(pixels[(h - 1) * w + x])
    for y in range(h):
        border.append(pixels[y * w])
        border.append(pixels[y * w + (w - 1)])
    mid = len(border) // 2
    br = sorted(p[0] for p in border)[mid]
    bg = sorted(p[1] for p in border)[mid]
    bb = sorted(p[2] for p in border)[mid]

    ink_pixels = [
        (r, g, b)
        for r, g, b in pixels
        if abs(r - br) + abs(g - bg) + abs(b - bb) > 95
    ]
    min_ink = max(4, int(w * h * 0.012))
    if len(ink_pixels) < min_ink:
        return False, ""
    red_cnt = sum(1 for r, g, b in ink_pixels if r > 150 and r - g > 55 and r - b > 55)
    if red_cnt >= max(2, int(len(ink_pixels) * 0.25)):
        return True, "红字"
    return True, "黑字"


def _extract_json_object(text: str) -> Optional[dict[str, Any]]:
    if not text:
        return None
    s = text.find("{")
    e = text.rfind("}")
    if s == -1 or e == -1 or e <= s:
        return None
    try:
        obj = json.loads(text[s : e + 1])
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


def _extract_json_array(text: str) -> Optional[list[Any]]:
    if not text:
        return None
    s = text.find("[")
    e = text.rfind("]")
    if s == -1 or e == -1 or e <= s:
        return None
    try:
        arr = json.loads(text[s : e + 1])
        return arr if isinstance(arr, list) else None
    except Exception:
        return None


async def _call_openai_compat(
    session: aiohttp.ClientSession,
    *,
    chat_url: str,
    api_key: str,
    model: str,
    provider: str,
    messages: list[dict[str, Any]],
    disable_thinking: bool = True,
    max_tokens: int = 2048,
    timeout_sec: float = 60.0,
) -> tuple[int, str, str]:
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    if disable_thinking and provider in ("deepseek", "zhipu"):
        payload["thinking"] = {"type": "disabled"}
    async with session.post(
        chat_url,
        headers=headers,
        json=payload,
        timeout=aiohttp.ClientTimeout(total=timeout_sec, connect=10.0),
    ) as resp:
        raw = await resp.text()
        if resp.status != 200:
            return resp.status, "", raw[:300]
        data = json.loads(raw)
        msg = (data.get("choices") or [{}])[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            content = "".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        return 200, str(content or "").strip(), ""


def _build_locator_image(
    im: Image.Image,
    ys: list[int],
    bands: list[tuple[int, int]],
) -> Image.Image:
    """Create an upscaled locator panel showing table title + leftmost columns with R0..Rn and K0..K3 markers."""
    num_rows = len(ys) - 1
    avg_row_h = max(8.0, (ys[-1] - ys[0]) / max(1, num_rows))
    scale = max(1.5, min(3.2, 32.0 / avg_row_h))

    show_cols = min(4, len(bands))
    left_x0 = bands[0][0]
    left_x1 = bands[show_cols - 1][1]
    label_w = 52
    col_bar_h = 22
    half = (num_rows + 1) // 2 if num_rows > 24 else num_rows

    def render_panel(r_start: int, r_end: int) -> Image.Image:
        sub_h = max(1, int(round((ys[r_end] - ys[r_start]) * scale)))
        sub_w = max(1, int(round((left_x1 - left_x0) * scale)))
        panel = Image.new("RGB", (label_w + sub_w + 8, col_bar_h + sub_h + 8), "white")
        crop = im.crop((left_x0, ys[r_start], left_x1, ys[r_end])).resize((sub_w, sub_h), Image.Resampling.LANCZOS)
        panel.paste(crop, (label_w, col_bar_h))
        d = ImageDraw.Draw(panel)
        for k in range(show_cols):
            kx = label_w + int(round((bands[k][0] - left_x0) * scale))
            d.line([(kx, 2), (kx, panel.height - 4)], fill=(40, 110, 220), width=1)
            d.text((kx + 4, 4), f"K{k}", fill=(20, 80, 200))
        for r in range(r_start, r_end):
            ry = col_bar_h + int(round((ys[r] - ys[r_start]) * scale))
            rh = max(10, int(round((ys[r + 1] - ys[r]) * scale)))
            d.line([(0, ry), (panel.width, ry)], fill=(220, 40, 40), width=1)
            d.text((4, ry + max(2, rh // 4)), f"R{r}", fill=(200, 0, 0))
        return panel

    p1 = render_panel(0, half)
    title_img: Optional[Image.Image] = None
    if ys[0] >= 10:
        t_raw = im.crop((0, 0, bands[-1][1], ys[0]))
        t_scale = min(2.0, 900.0 / max(1, t_raw.width))
        title_img = t_raw.resize(
            (max(1, int(t_raw.width * t_scale)), max(20, int(t_raw.height * t_scale))),
            Image.Resampling.LANCZOS,
        )

    th = (title_img.height + 14) if title_img else 6
    if half < num_rows:
        p2 = render_panel(half, num_rows)
        comb_w = max(p1.width + p2.width + 20, (title_img.width + 16) if title_img else 0)
        comb_h = th + max(p1.height, p2.height) + 6
        out = Image.new("RGB", (comb_w, comb_h), "white")
        if title_img:
            out.paste(title_img, (8, 6))
        out.paste(p1, (8, th))
        out.paste(p2, (p1.width + 20, th))
        return out

    comb_w = max(p1.width + 16, (title_img.width + 16) if title_img else 0)
    comb_h = th + p1.height + 6
    out = Image.new("RGB", (comb_w, comb_h), "white")
    if title_img:
        out.paste(title_img, (8, 6))
    out.paste(p1, (8, th))
    return out


async def try_parse_gridded_roster_image(
    session: aiohttp.ClientSession,
    *,
    image_url: str,
    vlm: dict[str, Any],
    llm: dict[str, Any],
    name_filter: str,
    template_id: str,
    extra_instruction: str,
    anchor_date: str,
    extract_payload_fn: Callable[[str], Optional[dict[str, Any]]],
    now_dt: Optional[dt.datetime],
    normalizer: Optional[Callable[[str, dt.datetime], str]],
) -> Optional[dict[str, Any]]:
    """Attempt grid-guided row/column slicing for dense multi-person roster tables.

    Returns None when the image is not a dense gridded table or the person is not found in the grid,
    allowing the caller to fall back smoothly to the general whole-image LLM pipeline.
    """
    if not name_filter or not image_url:
        return None
    im = decode_data_url_image(image_url)
    if im is None:
        return None

    ys, xs = detect_table_grid(im)
    if len(ys) < 7 or len(xs) < 7:
        return None
    bands = _build_col_bands(xs, im.width)
    if len(bands) < 6:
        return None

    num_rows = len(ys) - 1
    logger.info("[GRID ROSTER] 检测到密集网格排班表 (%d 行 × %d 列)，启动精准切片解析", num_rows, len(bands))

    # Step 1: Locate title, header rows, first date column, and target person's row(s)
    locator_img = _build_locator_image(im, ys, bands)
    loc_prompt = (
        f"图片上方是排班表标题，下方是表格最左侧的若干列。每行左侧有红字行号 R0, R1, R2...，每列顶部有蓝字列号 K0, K1, K2...。\n"
        f"请精准找出以下 5 项：\n"
        f"1. table_title: 完整表格标题（没有则为空字符串）\n"
        f"2. header_rows: 表头行号数组（包含星期/日期/姓名表头的行，如 [0, 1]）\n"
        f"3. first_date_col: 第一个日期数据列的 K 编号整数（如 K2 是 1日/Tue，则填 2）\n"
        f"4. target_rows: 姓名匹配「{name_filter}」的行号整数数组（允许轻微字形模糊或空格差异；若找不到则输出 []）\n"
        f"5. matched_name: 该行实际显示的姓名\n"
        '严格输出 JSON 对象：{"table_title":"...","header_rows":[0,1],"first_date_col":2,"target_rows":[21],"matched_name":"..."}'
    )
    st1, c1, err1 = await _call_openai_compat(
        session,
        chat_url=vlm["chat_url"],
        api_key=vlm["api_key"],
        model=vlm["model"],
        provider=vlm.get("provider", ""),
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": loc_prompt},
                    {"type": "image_url", "image_url": {"url": encode_png_data_url(locator_img)}},
                ],
            }
        ],
        disable_thinking=True,
        max_tokens=1024,
        timeout_sec=45.0,
    )
    if st1 != 200:
        logger.warning("[GRID ROSTER] Step1 定位失败 HTTP %s: %s", st1, err1[:120])
        return None
    loc_data = _extract_json_object(c1)
    if not loc_data:
        logger.warning("[GRID ROSTER] Step1 JSON 解析失败: %r", c1[:200])
        return None

    raw_h_rows = [int(r) for r in (loc_data.get("header_rows") or []) if isinstance(r, (int, float)) and 0 <= int(r) < num_rows]
    raw_t_rows = [int(r) for r in (loc_data.get("target_rows") or []) if isinstance(r, (int, float)) and 0 <= int(r) < num_rows]
    if not raw_h_rows or not raw_t_rows:
        logger.info("[GRID ROSTER] 未在左侧姓名列定位到「%s」，回退通用解析", name_filter)
        return None

    first_date_col = int(loc_data.get("first_date_col") or 1)
    first_date_col = max(1, min(first_date_col, len(bands) - 2))
    date_bands = bands[first_date_col:]
    if len(date_bands) < 3:
        return None

    title = str(loc_data.get("table_title") or "").strip()
    matched_name = str(loc_data.get("matched_name") or name_filter).strip()
    h_y0 = ys[min(raw_h_rows)]
    h_y1 = ys[max(raw_h_rows) + 1]
    avg_row_h = max(8.0, (ys[-1] - ys[0]) / max(1, num_rows))
    zoom = max(2.0, min(4.5, 44.0 / avg_row_h))

    # Step 2: Slice target row(s) into zoomed 6-column strips and read all chunks in parallel
    chunk_size = 6
    all_row_tables: list[str] = []
    for t_row in raw_t_rows[:3]:
        r_y0, r_y1 = ys[t_row], ys[t_row + 1]
        ctx_row = t_row - 1 if (t_row - 1 > max(raw_h_rows)) else None
        ink_map = [analyze_cell_ink(im, b0, r_y0, b1, r_y1) for b0, b1 in date_bands]

        tasks = []
        chunk_descriptors: list[list[tuple[str, bool, str]]] = []
        for ci in range(0, len(date_bands), chunk_size):
            sub_bands = date_bands[ci : ci + chunk_size]
            x_left = sub_bands[0][0]
            x_right = sub_bands[-1][1]
            sw = max(1, int(round((x_right - x_left) * zoom)))
            hh = max(1, int(round((h_y1 - h_y0) * zoom)))
            rh = max(1, int(round((r_y1 - r_y0) * zoom)))
            ch = max(1, int(round((ys[ctx_row + 1] - ys[ctx_row]) * zoom))) if ctx_row is not None else 0

            top_bar = 26
            gap = 6
            left_pad = 72
            total_h = top_bar + hh + gap + (ch + 4 if ch else 0) + rh + 14
            canvas = Image.new("RGB", (left_pad + sw + 12, total_h), "white")
            hc = im.crop((x_left, h_y0, x_right, h_y1)).resize((sw, hh), Image.Resampling.LANCZOS)
            rc = im.crop((x_left, r_y0, x_right, r_y1)).resize((sw, rh), Image.Resampling.LANCZOS)
            canvas.paste(hc, (left_pad, top_bar))
            d = ImageDraw.Draw(canvas)
            d.text((8, top_bar + hh // 3), "HEADER", fill=(40, 40, 40))

            cur_y = top_bar + hh + gap
            if ctx_row is not None:
                cc = im.crop((x_left, ys[ctx_row], x_right, ys[ctx_row + 1])).resize((sw, ch), Image.Resampling.LANCZOS)
                canvas.paste(cc, (left_pad, cur_y))
                d.text((8, cur_y + ch // 3), "REF", fill=(135, 135, 135))
                cur_y += ch + 4

            d.rectangle([left_pad - 2, cur_y - 3, left_pad + sw + 2, cur_y + rh + 2], outline=(220, 20, 20), width=3)
            canvas.paste(rc, (left_pad, cur_y))
            d.text((6, cur_y + rh // 3), "TARGET->", fill=(200, 0, 0))

            col_ids: list[str] = []
            non_empty_desc: list[str] = []
            desc_tuple_list: list[tuple[str, bool, str]] = []
            for j, (bx0, _bx1) in enumerate(sub_bands):
                abs_idx = ci + j
                cid = f"C{abs_idx + 1}"
                col_ids.append(cid)
                lx = left_pad + int(round((bx0 - x_left) * zoom))
                d.line([(lx, 2), (lx, total_h - 4)], fill=(200, 0, 0), width=1)
                d.text((lx + 6, 6), cid, fill=(180, 0, 0))
                has_ink, color_lbl = ink_map[abs_idx]
                desc_tuple_list.append((cid, has_ink, color_lbl))
                if has_ink:
                    non_empty_desc.append(f"{cid}({color_lbl})")
            d.line([(left_pad + sw, 2), (left_pad + sw, total_h - 4)], fill=(200, 0, 0), width=1)
            chunk_descriptors.append(desc_tuple_list)

            hint_lines = [
                f"这是排班表的高清局部切片（列号：{', '.join(col_ids)}）。",
                f"顶部 HEADER 是日期表头；中间 REF 行仅用于参照正常字体风格（绝不要输出 REF 行）；最下方红框 TARGET-> 才是【{matched_name}】的班次行。",
                (
                    f"像素检测已确认红框 TARGET 行中只有以下列一定有文字，其余列都是空白（cell 必须输出 \"\"）："
                    f"{', '.join(non_empty_desc) if non_empty_desc else '全部为空白'}。"
                ),
                (
                    "颜色与字形辨认规则：黑字通常是白班/中班/机动/休假（如 D1~D8、DT、DT2、E8、E12、M、S、R、P、A、O、Leader），"
                    "切勿把黑字斜体 M 误看成 N，切勿把黑字斜体 D2/D3/D4 误看成 N2/N3/N4；红字通常是夜班或红字标记（如 N1~N4、NH、K、黄底红字 O）。"
                    "所有被像素检测确认有文字的列都必须输出非空 cell，不要漏掉最后一列。"
                ),
                '严格按列号顺序输出 JSON 数组：[{"col":"C1","header":"Tue 1","cell":"S"}]',
            ]
            if template_id != "hospital":
                hint_lines[3] = "对像素检测确认有文字的列请仔细辨认完整文字或班次/课程代号（注意区分红字与黑字，切勿漏字或留空）。"

            tasks.append(
                _call_openai_compat(
                    session,
                    chat_url=vlm["chat_url"],
                    api_key=vlm["api_key"],
                    model=vlm["model"],
                    provider=vlm.get("provider", ""),
                    messages=[
                        {
                            "role": "user",
                            "content": [
                                {"type": "text", "text": "\n".join(hint_lines)},
                                {"type": "image_url", "image_url": {"url": encode_png_data_url(canvas)}},
                            ],
                        }
                    ],
                    disable_thinking=True,
                    max_tokens=1500,
                    timeout_sec=55.0,
                )
            )

        chunk_results = await asyncio.gather(*tasks)
        row_cells: list[dict[str, str]] = []
        for idx_ch, (st_c, txt_c, _err_c) in enumerate(chunk_results):
            arr = _extract_json_array(txt_c) if st_c == 200 else None
            by_col: dict[str, dict[str, Any]] = {}
            if arr:
                for item in arr:
                    if isinstance(item, dict) and item.get("col"):
                        by_col[str(item["col"]).strip().upper()] = item
            for cid, has_ink, color_lbl in chunk_descriptors[idx_ch]:
                rec = by_col.get(cid, {})
                hdr = str(rec.get("header") or "").strip()
                # 像素确认无墨迹的空白格强制置空，杜绝串列或幻觉
                cell_val = str(rec.get("cell") or "").strip() if has_ink else ""
                row_cells.append({"col": cid, "header": hdr, "cell": cell_val, "color": color_lbl})

        rows_md = "\n".join(
            f"{c['col']}: header={c['header']!r} | cell={c['cell']!r}" + (f" ({c['color']})" if c["cell"] and c["color"] else "")
            for c in row_cells
        )
        all_row_tables.append(rows_md)

    # Step 3: Primary LLM final assembly (date continuity inference + extra instructions)
    target_llm = llm if (llm.get("chat_url") and llm.get("model")) else vlm
    combined_table = "\n\n---\n\n".join(all_row_tables)
    stage3_lines = [
        f"当前北京时间：{anchor_date}。",
        f"排班表标题：{title or '未标注'}",
        f"目标人员：{matched_name}",
        "以下是通过网格逐列高清切片提取出的完整有序数据（从第 1 列到最后一列按时间连续排列，包含空白列与特殊表头如科研日/党日/跨月日期）：",
        combined_table,
        "",
        "请完成以下整理工作：",
        "1. 结合标题中的年份月份以及相邻列的连续日期顺序，推算每一列的确切日期（例如夹在 8 日和 11 日之间的“科研日”“党日”分别为 12/09 和 12/10，“1月1日”为 01/01）。",
        "2. 只输出 cell 非空的排班记录，按日期先后顺序排列，每条 text 格式为 `MM/DD 班次或事项`。",
        "3. 严格保持从格子读出的班次代号，不要臆造不存在的班次。",
    ]
    if extra_instruction:
        stage3_lines.append(f"4. 必须严格遵守用户补充要求：{extra_instruction}")
    stage3_lines.append(
        '严格输出 JSON 对象：{"table_title":"...","summary":"一句话总结（含姓名、月份与条数）","items":[{"text":"MM/DD 班次"}]}'
    )

    st3, c3, err3 = await _call_openai_compat(
        session,
        chat_url=target_llm["chat_url"],
        api_key=target_llm["api_key"],
        model=target_llm["model"],
        provider=target_llm.get("provider", ""),
        messages=[{"role": "user", "content": "\n".join(stage3_lines)}],
        disable_thinking=True,
        max_tokens=3072,
        timeout_sec=60.0,
    )
    if st3 != 200:
        logger.warning("[GRID ROSTER] Step3 LLM 汇总失败 HTTP %s: %s", st3, err3[:120])
        return None

    parsed = extract_payload_fn(c3)
    if parsed is None:
        return None

    ref_dt = now_dt or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    final_items: list[dict[str, str]] = []
    seen: set[str] = set()
    for it in parsed["items"]:
        text = it["text"]
        if normalizer is not None:
            try:
                text = normalizer(text, ref_dt)
            except Exception:
                pass
        text = text.strip()[:160]
        if text and text not in seen:
            seen.add(text)
            final_items.append({"text": text})

    summary = parsed.get("summary") or f"{matched_name} 共解析到 {len(final_items)} 条排班记录"
    return {
        "status": "ok",
        "table_title": parsed.get("table_title") or title,
        "summary": summary,
        "items": final_items,
        "model_used": f"网格精准切片 ({vlm['model']} → {target_llm['model']})",
        "stage2_used": True,
        "grid_mode": True,
    }


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters:
        idx = idx * 26 + (ord(ch.upper()) - ord("A") + 1)
    return idx - 1


def extract_spreadsheet_text(filename: str, raw_bytes: bytes) -> str:
    """Zero-dependency extractor for .xlsx, .csv, and .tsv spreadsheets into clean TSV text for LLM parsing."""
    low = (filename or "").lower()
    if low.endswith(".xlsx"):
        with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
            shared: list[str] = []
            if "xl/sharedStrings.xml" in zf.namelist():
                root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for si in root.iter():
                    if si.tag.endswith("}si") or si.tag == "si":
                        texts = [el.text or "" for el in si.iter() if el.tag.endswith("}t") or el.tag == "t"]
                        shared.append("".join(texts).replace("\n", " ").strip())

            sheet_names = sorted(
                n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")
            )
            if not sheet_names:
                raise ValueError("Excel 文件中未找到工作表")
            sroot = ET.fromstring(zf.read(sheet_names[0]))
            lines: list[str] = []
            for row_el in sroot.iter():
                if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                    continue
                row_vals: dict[int, str] = {}
                max_col = -1
                for c_el in row_el:
                    if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                        continue
                    ref = c_el.attrib.get("r", "")
                    m = _CELL_REF_RE.match(ref)
                    c_idx = _col_letters_to_index(m.group(1)) if m else (max_col + 1)
                    ctype = c_el.attrib.get("t", "")
                    val = ""
                    if ctype == "inlineStr":
                        val = "".join(el.text or "" for el in c_el.iter() if el.tag.endswith("}t") or el.tag == "t")
                    else:
                        v_el = next((ch for ch in c_el if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        if v_el is not None and v_el.text is not None:
                            if ctype == "s":
                                si_idx = int(v_el.text)
                                val = shared[si_idx] if 0 <= si_idx < len(shared) else v_el.text
                            else:
                                val = v_el.text
                    val = val.replace("\t", " ").replace("\n", " ").strip()
                    if val:
                        row_vals[c_idx] = val
                        if c_idx > max_col:
                            max_col = c_idx
                if max_col >= 0:
                    cols = [row_vals.get(i, "") for i in range(max_col + 1)]
                    lines.append("\t".join(cols))
            return "\n".join(lines[:150])

    # CSV / TSV / plain text
    text = ""
    for enc in ("utf-8-sig", "gb18030", "utf-8"):
        try:
            text = raw_bytes.decode(enc)
            break
        except Exception:
            continue
    if not text:
        raise ValueError("无法解码表格文件，请另存为 UTF-8 CSV 或 Excel (.xlsx)")
    if low.endswith(".csv"):
        reader = csv.reader(io.StringIO(text))
        return "\n".join("\t".join(cell.strip() for cell in row) for row in reader if any(c.strip() for c in row))
    return text.strip()
