"""LLM/VLM-powered schedule & shift-roster parser with robust JSON extraction and two-stage refinement."""
from __future__ import annotations

import datetime as dt
import json
import logging
import re
from typing import Any, Callable, Optional

import aiohttp

from core.storage import OCR_TEMPLATES
from providers.registry import resolve_effective_llm, resolve_effective_vlm
from services.grid_roster import try_parse_gridded_roster_image

logger = logging.getLogger("SmartDesk.ScheduleParser")

_WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def _format_beijing_anchor(now_dt: Optional[dt.datetime]) -> str:
    if now_dt is None:
        tz = dt.timezone(dt.timedelta(hours=8))
        now_dt = dt.datetime.now(tz)
    wd = _WEEKDAY_CN[now_dt.weekday()]
    return f"{now_dt.year}年{now_dt.month:02d}月{now_dt.day:02d}日 {wd}"


def _build_parse_prompt(
    *,
    template_id: str,
    stored_custom_prompt: str,
    name_filter: str,
    extra_instruction: str,
    now_dt: Optional[dt.datetime],
    is_image: bool,
) -> str:
    anchor = _format_beijing_anchor(now_dt)
    tpl_id = (template_id or "general").strip().lower()
    if tpl_id == "custom" and (stored_custom_prompt or "").strip():
        role_hint = stored_custom_prompt.strip()
    elif tpl_id in OCR_TEMPLATES and OCR_TEMPLATES[tpl_id].get("prompt"):
        role_hint = OCR_TEMPLATES[tpl_id]["prompt"]
    else:
        role_hint = OCR_TEMPLATES["general"]["prompt"]

    source_desc = "排班表/日程图片" if is_image else "排班表/日程文本或表格内容"
    lines = [
        f"你是一位严谨、擅长解析复杂二维排班表与日程的大模型专家。当前北京时间是：{anchor}。",
        f"任务背景：{role_hint}",
        f"请仔细分析提供的{source_desc}，严格遵守以下解析规范：",
        "1. 先定位标题中的年份、月份与表头日期（注意区分行表头与列表头、合并单元格、跨月日期、班次图例/缩写如 白/早/中/夜/下夜/休/值班/A/P/N）。",
        "2. 逐行逐列精准核对【日期 ↔ 人员 ↔ 班次/时间/备注】的交叉对应关系，绝不错行、错列或凭空编造不存在的班次。",
        "3. 若表格只写了“日”（如 7、8、9 或 7日）或星期（周一~周日）而未写月份，请结合表头月份或当前日期推算为标准两位月/日格式 MM/DD（如 12/07）。",
        "4. 每条记录的 text 必须简洁清晰，优先以 `MM/DD ` 开头（例如 `12/07 白班`、`12/08 夜班 20:00-08:00`）；每日/每周固定安排可用 `每天 ` 或 `每周一 ` 开头。",
        "5. 按日期先后顺序排列，去除完全重复的条目。",
        "6. 请只输出一个合法的 JSON 对象（不要在 JSON 外写多余说明，不要使用省略号），格式严格如下：",
        '{"table_title": "识别到的表格标题（无则留空）", "summary": "一句话总结（含人数/月份/条数）", "items": [{"text": "MM/DD 班次或事项 时间/备注"}]}',
        '若确实找不到任何匹配记录，输出：{"table_title": "", "summary": "未找到匹配的日程或排班记录", "items": []}',
    ]
    if name_filter:
        lines.append(
            f"【重要筛选条件】只提取与「{name_filter}」相关的排班/日程（忽略姓名中的空格差异，如“张 三”等同于“张三”）；其他无关人员的排班不要输出。"
        )
    else:
        lines.append("【范围】未指定姓名筛选，请提取全部日程/排班记录（多人员排班表请在每条 text 中保留人员姓名以便区分）。")
    if extra_instruction:
        lines.append(f"【用户补充要求】{extra_instruction}")
    return "\n".join(lines)


def _normalize_entry(entry: Any) -> str:
    if isinstance(entry, str):
        return entry.strip()
    if not isinstance(entry, dict):
        return ""
    direct = str(entry.get("text") or "").strip()
    if direct:
        return direct
    parts: list[str] = []
    date_part = str(entry.get("date") or entry.get("day") or entry.get("weekday") or "").strip()
    if date_part:
        parts.append(date_part)
    person = str(entry.get("name") or entry.get("person") or entry.get("staff") or "").strip()
    if person:
        parts.append(person)
    main = str(
        entry.get("shift")
        or entry.get("title")
        or entry.get("event")
        or entry.get("course")
        or entry.get("content")
        or ""
    ).strip()
    if main:
        parts.append(main)
    time_part = str(entry.get("time") or entry.get("period") or "").strip()
    if time_part and time_part not in main:
        parts.append(time_part)
    note = str(entry.get("note") or entry.get("remark") or entry.get("location") or "").strip()
    if note and note not in main:
        parts.append(note)
    return " ".join(p for p in parts if p).strip()


def _coerce_parsed_json(obj: Any) -> Optional[dict[str, Any]]:
    if isinstance(obj, list):
        raw_items = obj
        title = ""
        summary = ""
    elif isinstance(obj, dict):
        raw_items = None
        for key in ("items", "schedules", "shifts", "records", "events", "data", "list"):
            if isinstance(obj.get(key), list):
                raw_items = obj[key]
                break
        if raw_items is None:
            # 单个条目字典容错
            single = _normalize_entry(obj)
            if single:
                raw_items = [obj]
            else:
                return None
        title = str(obj.get("table_title") or obj.get("title") or "").strip()[:120]
        summary = str(obj.get("summary") or "").strip()[:200]
    else:
        return None

    items: list[dict[str, str]] = []
    seen: set[str] = set()
    for entry in raw_items[:100]:
        text = _normalize_entry(entry)[:160]
        if text and text not in seen:
            seen.add(text)
            items.append({"text": text})
    return {"table_title": title, "summary": summary, "items": items}


def extract_schedule_payload(raw_text: str) -> Optional[dict[str, Any]]:
    """Robustly extract schedule JSON even when a model wraps it in prose, <think>, or code fences."""
    if not raw_text:
        return None
    cleaned = _THINK_TAG_RE.sub("", str(raw_text)).strip()
    if not cleaned:
        return None

    candidates: list[str] = []
    # 1) Prefer fenced code blocks (take last first in case model showed an example earlier)
    fences = _CODE_FENCE_RE.findall(cleaned)
    for block in reversed(fences):
        b = block.strip()
        if b:
            candidates.append(b)
    # 2) Whole text
    candidates.append(cleaned)

    decoder = json.JSONDecoder()
    for text in candidates:
        try:
            parsed = json.loads(text)
            coerced = _coerce_parsed_json(parsed)
            if coerced is not None:
                return coerced
        except Exception:
            pass

        # Scan for first valid JSON object/array inside prose
        for idx, ch in enumerate(text):
            if ch not in "{[":
                continue
            try:
                parsed, _end = decoder.raw_decode(text, idx)
                coerced = _coerce_parsed_json(parsed)
                if coerced is not None:
                    return coerced
            except Exception:
                continue
    return None


async def _call_chat_model(
    session: aiohttp.ClientSession,
    *,
    chat_url: str,
    api_key: str,
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int = 4096,
    timeout_sec: float = 90.0,
) -> tuple[int, str, str]:
    """Call an OpenAI-compatible chat/vision completion endpoint with full reasoning enabled."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.1,
    }
    async with session.post(
        chat_url,
        headers=headers,
        json=payload,
        timeout=aiohttp.ClientTimeout(total=timeout_sec, connect=10.0),
    ) as resp:
        raw_body = await resp.text()
        if resp.status != 200:
            return resp.status, "", raw_body[:400]
        data = json.loads(raw_body)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            # Some OpenAI-compatible providers return segmented content arrays
            content = "".join(
                str(part.get("text", "")) for part in content if isinstance(part, dict)
            )
        content_str = str(content or "").strip()
        reasoning_str = str(msg.get("reasoning_content") or "").strip()
        # If a reasoning model left content empty but wrote JSON in reasoning, fallback safely
        return 200, content_str or reasoning_str, ""


def _friendly_upstream_error(status: int, err_body: str, is_vision: bool, model: str) -> str:
    low = (err_body or "").lower()
    if is_vision and status in (400, 422) and any(
        k in low for k in ("image", "vision", "multimodal", "content", "unsupported")
    ):
        return (
            f"当前视觉模型 ({model}) 不支持图像输入。"
            "请在「模型与引擎 → 视觉大模型 (VLM)」选择支持看图的模型（如 deepseek-flash、glm-4v-flash、qwen-vl-plus、gpt-4o-mini），"
            "或切换到「粘贴文本 / 表格」直接用主力大模型解析。"
        )
    if status == 401:
        return f"模型 ({model}) 鉴权失败 (HTTP 401)，请检查「模型与引擎」中的 API Key。"
    if status == 429:
        return f"模型 ({model}) 触发限流或余额不足 (HTTP 429)，请稍后再试。"
    detail = ""
    try:
        j = json.loads(err_body)
        detail = str((j.get("error") or {}).get("message") or j.get("message") or "").strip()[:140]
    except Exception:
        detail = (err_body or "").strip()[:140]
    return f"大模型返回 HTTP {status}" + (f": {detail}" if detail else "")


async def parse_schedule_with_llm(
    session: aiohttp.ClientSession,
    settings: dict[str, Any],
    *,
    image_url: str = "",
    raw_text: str = "",
    name_filter: str = "",
    template_id: str = "general",
    extra_instruction: str = "",
    deep_refine: bool = False,
    now_dt: Optional[dt.datetime] = None,
    normalizer: Optional[Callable[[str, dt.datetime], str]] = None,
) -> dict[str, Any]:
    """Parse a schedule image or pasted text/table using VLM/LLM with automatic LLM second-pass structuring."""
    asst = settings.get("assistant", {})
    stored_custom = str(asst.get("ocr_custom_prompt") or "")
    has_image = bool(image_url)
    has_text = bool((raw_text or "").strip())
    if not has_image and not has_text:
        raise ValueError("请上传排班表图片，或粘贴排班文字/表格内容")

    llm = resolve_effective_llm(settings)
    vlm = resolve_effective_vlm(settings)

    prompt = _build_parse_prompt(
        template_id=template_id,
        stored_custom_prompt=stored_custom,
        name_filter=name_filter,
        extra_instruction=extra_instruction,
        now_dt=now_dt,
        is_image=has_image,
    )

    stage2_used = False
    model_used = ""
    raw_stage1 = ""
    parsed: Optional[dict[str, Any]] = None

    if has_image:
        if not vlm["chat_url"] or not vlm["model"]:
            raise ValueError(
                "未配置视觉大模型 (VLM)。请在「模型与引擎」配置视觉模型，或切换「文字 / Excel 表格」用主力大模型解析。"
            )

        # 针对多人员大表格排班图（如 40人×31天 医院排班表），优先启用「网格精准切片 + 像素墨迹验证 + 大模型汇总」
        if name_filter:
            try:
                grid_res = await try_parse_gridded_roster_image(
                    session,
                    image_url=image_url,
                    vlm=vlm,
                    llm=llm,
                    name_filter=name_filter,
                    template_id=template_id,
                    extra_instruction=extra_instruction,
                    anchor_date=_format_beijing_anchor(now_dt),
                    extract_payload_fn=extract_schedule_payload,
                    now_dt=now_dt,
                    normalizer=normalizer,
                )
                if grid_res is not None:
                    return grid_res
            except Exception as grid_exc:
                logger.warning("[SCHEDULE PARSER] 网格切片回退通用解析: %s", grid_exc)

        model_used = vlm["model"]

        if deep_refine and llm["chat_url"] and llm["model"]:
            # 两阶段高精度模式：Stage 1 让 VLM 完整还原原始排班表格（Markdown/明细），Stage 2 交给主力 LLM 深度核对与提取
            vlm_extract_prompt = (
                "请完整、忠实地把这张排班表/日程图片中的所有文字与二维表格还原为清晰的结构化 Markdown 表格或逐行明细。"
                "务必保留表头标题、年份月份、每一个日期列、每一位姓名行以及对应格子的班次/时间/备注，不要遗漏任何一格，也不要猜测。"
            )
            if name_filter:
                vlm_extract_prompt += f" 请特别准确核对「{name_filter}」这一行/列与日期表头的对齐关系。"
            messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": vlm_extract_prompt},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                }
            ]
        else:
            messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": image_url}},
                    ],
                }
            ]

        status, content, err_body = await _call_chat_model(
            session,
            chat_url=vlm["chat_url"],
            api_key=vlm["api_key"],
            model=vlm["model"],
            messages=messages,
            max_tokens=4096,
            timeout_sec=90.0,
        )
        if status != 200:
            raise RuntimeError(_friendly_upstream_error(status, err_body, True, vlm["model"]))

        raw_stage1 = content
        if not deep_refine:
            parsed = extract_schedule_payload(content)

        # Stage 2：当开启深度精校，或 VLM 返回了自然语言/表格而非 JSON 时，自动交给主力 LLM 二次结构化精修
        if parsed is None and raw_stage1 and llm["chat_url"] and llm["model"]:
            stage2_used = True
            text_prompt = _build_parse_prompt(
                template_id=template_id,
                stored_custom_prompt=stored_custom,
                name_filter=name_filter,
                extra_instruction=extra_instruction,
                now_dt=now_dt,
                is_image=False,
            )
            stage2_messages = [
                {"role": "system", "content": text_prompt},
                {
                    "role": "user",
                    "content": f"以下是视觉模型从排班表图片中提取出的内容，请你仔细核对日期、姓名与班次对齐关系，整理并输出严格 JSON：\n\n{raw_stage1}",
                },
            ]
            st2, content2, err2 = await _call_chat_model(
                session,
                chat_url=llm["chat_url"],
                api_key=llm["api_key"],
                model=llm["model"],
                messages=stage2_messages,
                max_tokens=4096,
                timeout_sec=75.0,
            )
            if st2 == 200 and content2:
                parsed = extract_schedule_payload(content2)
                model_used = f"{vlm['model']} → {llm['model']}"
            else:
                logger.warning("[SCHEDULE PARSER] Stage2 LLM 精校失败 HTTP %s: %s", st2, err2[:160])
    else:
        # 纯文本 / 复制表格模式：直接调用主力文本大模型解析
        if not llm["chat_url"] or not llm["model"]:
            raise ValueError("请先在「模型与引擎」中配置大语言模型 (LLM)")
        model_used = llm["model"]
        text_messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": f"请解析以下排班/日程内容：\n\n{raw_text.strip()[:12000]}"},
        ]
        status, content, err_body = await _call_chat_model(
            session,
            chat_url=llm["chat_url"],
            api_key=llm["api_key"],
            model=llm["model"],
            messages=text_messages,
            max_tokens=4096,
            timeout_sec=75.0,
        )
        if status != 200:
            raise RuntimeError(_friendly_upstream_error(status, err_body, False, llm["model"]))
        parsed = extract_schedule_payload(content)

    if parsed is None:
        logger.warning("[SCHEDULE PARSER] 未能提取合法 JSON，原始片段: %r", (raw_stage1 or "")[:240])
        raise RuntimeError("大模型返回内容格式异常，未能提取出排班列表，请重试或勾选「两阶段深度精校」")

    ref_dt = now_dt or dt.datetime.now(dt.timezone(dt.timedelta(hours=8)))
    final_items: list[dict[str, str]] = []
    seen_norm: set[str] = set()
    for it in parsed["items"]:
        text = it["text"]
        if normalizer is not None:
            try:
                text = normalizer(text, ref_dt)
            except Exception:
                pass
        text = text.strip()[:160]
        if text and text not in seen_norm:
            seen_norm.add(text)
            final_items.append({"text": text})

    summary = parsed.get("summary") or (
        f"共解析到 {len(final_items)} 条排班/日程记录" if final_items else "未找到匹配的排班或日程记录"
    )
    return {
        "status": "ok",
        "table_title": parsed.get("table_title") or "",
        "summary": summary,
        "items": final_items,
        "model_used": model_used,
        "stage2_used": stage2_used,
    }
