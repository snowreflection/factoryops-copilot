"""Validate one supported analysis scope before any local or model tool call."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any


# Regex patterns for direct entity extraction from Chinese & English questions.
_LINE_ID_RE = re.compile(r"(?<![a-z0-9])L-[a-z0-9]+-[a-z0-9]+", re.IGNORECASE)
_FACTORY_ID_RE = re.compile(r"PLT-[a-z0-9]+", re.IGNORECASE)
_SQL_CODE_RE = re.compile(r"```(?:sql)?\s*(.*?)```", re.IGNORECASE | re.DOTALL)
_INLINE_SQL_RE = re.compile(r"^\s*(?:SELECT|WITH)\b.+", re.IGNORECASE | re.DOTALL)

# Natural-language aliases mapped to canonical line IDs.
_LINE_ALIASES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("苏州smt-2", "苏州smt2", "苏州2号线", "苏州二号线", "苏州b2", "smt-2", "sz-02", "sz02"), "L-SZ-02"),
    (("苏州smt-1", "苏州smt1", "苏州1号线", "苏州一号线", "smt-1", "sz-01", "sz01"), "L-SZ-01"),
    (("苏州3号线", "苏州三号线", "车规组装", "sz-03", "sz03"), "L-SZ-03"),
    (("无锡1号线", "无锡一号线", "工控主板", "wx-01", "wx01"), "L-WX-01"),
    (("无锡2号线", "无锡二号线", "伺服驱动", "wx-02", "wx02"), "L-WX-02"),
    (("无锡3号线", "无锡三号线", "传感模块", "wx-03", "wx03"), "L-WX-03"),
    (("成都1号线", "成都一号线", "电源主板", "cd-01", "cd01"), "L-CD-01"),
    (("成都2号线", "成都二号线", "逆变器", "cd-02", "cd02"), "L-CD-02"),
    (("成都3号线", "成都三号线", "电源装配", "机械臂产线", "cd-03", "cd03"), "L-CD-03"),
)


@dataclass
class ParsedRequest:
    intent: str
    factory_id: str | None
    line_id: str | None
    shift_code: str | None
    product_id: str | None
    date_start: str
    date_end: str
    recent_days: int
    custom_sql: str | None = None
    equipment_id: str | None = None
    lowest: bool = False
    quality_order: str | None = None


def _extract_custom_sql(question: str) -> str | None:
    fenced = _SQL_CODE_RE.search(question)
    if fenced:
        candidate = fenced.group(1).strip()
        if candidate:
            return candidate
    if _INLINE_SQL_RE.match(question.strip()):
        return question.strip()
    # Handle "帮我运行 SQL: SELECT ..." or "执行查询 SELECT ..."
    m = re.search(r"\b((?:SELECT|WITH)\b[\s\S]+)", question, re.IGNORECASE)
    if m and any(kw in question.lower() for kw in ("sql", "select ", "with ", "查询语句", "执行")):
        candidate = m.group(1).strip()
        if re.search(r"\bFROM\b", candidate, re.IGNORECASE) or candidate.upper().startswith("SELECT 1"):
            return candidate
    return None


_CN_DAY_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
_CN_DAY_DIGITS["两"] = 2
_EN_DAY_DIGITS = dict(zip("one two three four five six seven eight nine ten".split(), range(1, 11)))
_DURATION_RE = re.compile(
    r"(?<![\d.+-])(\d+|[零〇一二两三四五六七八九十百千万]+)\s*天"
    r"|(?<![\d.+-])(\d+)\s*(?:days?\b|d\b)"
    r"|\b(one|two|three|four|five|six|seven|eight|nine|ten)\s+days?\b",
    re.IGNORECASE,
)


def _duration_days(token: str) -> int:
    if token.isdecimal():
        return int(token)
    if token.lower() in _EN_DAY_DIGITS:
        return _EN_DAY_DIGITS[token.lower()]
    if len(token) == 1 and token in _CN_DAY_DIGITS:
        return _CN_DAY_DIGITS[token]
    match = re.fullmatch(r"([二三四五六七八九]?)十([一二三四五六七八九]?)", token)
    if match:
        tens, units = match.groups()
        return 10 * _CN_DAY_DIGITS.get(tens, 1) + _CN_DAY_DIGITS.get(units, 0)
    raise ValueError("请使用明确的整数天数，例如近14天。")


def _window(question, ctx, bounds):
    """Resolve an inclusive interval or refuse an explicit unsupported date expression."""
    first, last = map(date.fromisoformat, bounds)
    iso_date = r"(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)"
    dates = [date.fromisoformat(d) for d in re.findall(iso_date, question)]
    date_text = re.sub(iso_date, " ", question)
    if re.search(
        r"\d+\s*(?:\.\d+|[-~～至到]\s*\d+)\s*(?:天|days?\b|d\b)"
        r"|\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)[ -]+(?:one|two|three|four|five|six|seven|eight|nine)\s+days?\b",
        date_text,
        re.IGNORECASE,
    ):
        raise ValueError("请使用单个明确的整数天数。")
    matches = list(_DURATION_RE.finditer(date_text))
    durations = [_duration_days(next(t for t in m.groups() if t is not None)) for m in matches]
    if len(dates) > 2 or len(durations) > 1 or (len(dates) == 2 and durations):
        raise ValueError("请一次查询一个日期区间。")
    # A relative point ("two days ago") is not the same as a two-day interval.
    if any(re.match(r"\s*(?:前|后|ago\b|before\b|after\b)", date_text[m.end():], re.I) for m in matches):
        raise ValueError("相对日期请改用明确的 YYYY-MM-DD。")
    # Remove recognized durations before detecting unsupported or partial ranges.
    remaining = _DURATION_RE.sub(" ", date_text)
    # 80/20 is a named Pareto analysis, not a calendar date.
    if re.search(r"帕累托|pareto", question, re.I):
        remaining = re.sub(r"\b80\s*/\s*20\b", " ", remaining)
    if re.search(
        r"同比|去年|[上本下这]个?(?:月|周|星期|礼拜)|昨天|今天|明天|前天|后天|今日|昨日|明日|今年|季度"
        r"|[一二两三四五六七八九十百千万\d]+[年月周日天]"
        r"|[零〇一二两三四五六七八九十百千万\d]+(?:个?星期|个月)"
        r"|\d+[/-]\d+|近\s*(?:几|数|半|若干)|(?:几|数|半|若干|多|N)\s*天"
        r"|\d+(?:\.\d+|[-~～至到]\d+)\s*(?:天|days?\b|d\b)"
        r"|(?:\b(?:last|this|next|past)\s+(?:week|month|year|quarter)\b)"
        r"|\b(?:yesterday|today|tomorrow)\b|\b\d+\s*(?:weeks?|months?|years?)\b"
        r"|\b(?:\w+)\s+days?\b|\b\d+[/-]\d+\b"
        r"|\b(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,2}\b"
        r"|[+-]\s*(?=\d)\d+\s*(?:天|days?\b|d\b)",
        remaining,
        re.IGNORECASE,
    ):
        raise ValueError("请使用 YYYY-MM-DD 起止日期或近 N 天。")
    end = dates[-1] if dates else date.fromisoformat(ctx.get("date_end") or str(last))
    if durations:
        days = durations[0]
        if not 1 <= days <= (last - first).days + 1:
            raise ValueError("查询天数超出模拟范围。")
        start = end - timedelta(days=days - 1)
    elif dates:
        start = dates[0]
    elif ctx.get("date_start"):
        start = date.fromisoformat(ctx["date_start"])
    else:
        start = max(first, end - timedelta(days=13))
    if not first <= start <= end <= last:
        raise ValueError(f"日期超出模拟范围 {first} 至 {last}。")
    return str(start), str(end), (end - start).days + 1


def _one(matches, label):
    values = set(matches)
    if len(values) > 1:
        raise ValueError(f"请一次只选择一个{label}。")
    return next(iter(values), None)


def _dimensions(catalog, q, ctx, dims):
    """Resolve explicit IDs before aliases so an equipment suffix cannot become a line."""
    equipment = _one(re.findall(r"EQ-[A-Z0-9-]+", q), "设备")
    product = _one(re.findall(r"PRD-[A-Z0-9-]+", q), "产品") or ctx.get("product_id")
    text = re.sub(r"(?:EQ|PRD)-[A-Z0-9-]+", " ", q)
    lines = _LINE_ID_RE.findall(text)
    # Normalize shorthand even if it is invalid, so it reaches dimension validation.
    lines.extend(
        f"L-{city}-{number.zfill(2)}"
        for city, number in re.findall(r"(?<![A-Z0-9-])([A-Z]{2})-?(\d{1,3})(?![0-9])", text)
    )
    compact = re.sub(r"\s+", "", text.lower())
    for aliases, canonical in _LINE_ALIASES:
        if any(a in compact for a in aliases):
            lines.append(canonical)
    if equipment:
        lines.append(catalog.equipment_line(equipment))
    line = _one(lines, "产线")
    numbered = re.findall(r"([0-9一二三四五六七八九十]+)号线", compact)
    if numbered and (not line or len(set(numbered)) > 1):
        raise ValueError("请使用一条有效的产线编号。")

    factories = _FACTORY_ID_RE.findall(q)
    for f in dims["factories"]:
        if f["city"] in q:
            factories.append(f["factory_id"])
    for city, code in (("SUZHOU", "PLT-SZ"), ("WUXI", "PLT-WX"), ("CHENGDU", "PLT-CD")):
        if city in q:
            factories.append(code)
    factory = _one(factories, "工厂")
    # Reject an unknown named plant before falling back to the dashboard selection.
    plant_text = re.sub(r"^(?:请|帮我|查询|查一下|看看|分析|显示|统计|对比|给我)+", "", q)
    if not factory and re.search(
        r"[\u4e00-\u9fff]{2,}(?:工厂|厂区|(?<!全)厂)",
        re.sub(r"全厂|所有工厂|各工厂|工厂整体|模拟工厂", "", plant_text),
    ):
        raise ValueError("请指定已知工厂或使用全厂。")
    if not (factory or line or "全厂" in q):
        factory = ctx.get("factory_id")
        line = ctx.get("line_id")
    owners = {r["line_id"]: r["factory_id"] for r in dims["lines"]}
    if factory and factory not in owners.values():
        raise ValueError("未知工厂，请确认工厂编号。")
    if line:
        if line not in owners or (factory and owners[line] != factory):
            raise ValueError("请核对产线编号及所属工厂。")
        factory = owners[line]
    if product and product not in {r["product_id"] for r in dims["products"]}:
        raise ValueError("未知产品，请核对产品编号。")
    return factory, line, product, equipment


def _intent(q, ctx, equipment, both_shifts):
    action = ctx.get("intent")
    if action:
        if action not in ("anomaly", "event") or (action == "event" and not ctx.get("event_id")):
            raise ValueError("请从有效的预警或工单下钻。")
        return action
    if re.search(r"电费|能耗|工资|薪资|利润|收入|出勤率|订单金额", q):
        raise ValueError("模拟库不含此项指标。")
    if re.search(
        r"定义|口径|公式|怎么算|如何计算|标准作业|交接清单|SMED|什么是(?:OEE|FPY|MTTR|MTBF)|(?:OEE|FPY|MTTR|MTBF)是什么",
        q,
    ):
        return "sop"
    if re.search(r"上期|环比|基线|历史均值", q):
        if equipment or both_shifts or "OEE" not in q or re.search(r"MTTR|MTBF|FPY|报废", q):
            raise ValueError("目前支持 OEE 的上期或历史基线比较。")
        if re.search("上期|环比", q):
            if re.search("基线|历史均值", q):
                raise ValueError("请选择紧邻上期或历史基线。")
            return "prior"
        return "baseline"
    if equipment:
        if not re.search(r"MTTR|维修时长|修复时长", q) or both_shifts:
            raise ValueError("单台设备目前支持查询故障 MTTR。")
        return "equipment"
    if both_shifts:
        if re.search(r"MTTR|MTBF|FPY|报废|缺陷|SCRAP|DEFECT", q):
            raise ValueError("目前班次对比仅支持 OEE，请拆开查询其他指标。")
        return "shift"
    if re.search(r"哪台|设备排名|设备排行", q) and "MTTR" not in q and not re.search("维修时长|修复时长", q):
        raise ValueError("设备排名请指定 MTTR。")
    if re.search("报废(?:成本|金额|费用)|报废总额|报废件数|报废数量|SCRAPCOST|SCRAP(?:UNITS?|QUANTITY|COUNT)", q) and not re.search(
        "缺陷|DEFECT|排[名行]|最高|最低|最多|最少|MOST|HIGHEST|LOWEST", q
    ):
        if re.search(r"OEE|FPY|MTTR|MTBF|KPI", q):
            raise ValueError("请分开查询报废成本/件数和其他 KPI。")
        return "cost"
    if re.search("哪条|产线排名|产线排行|哪家|哪个工厂", q) and re.search("MTTR|MTBF|最高|最低", q):
        raise ValueError("目前仅支持按设备比较 MTTR，请明确分析对象。")
    if re.search("总览|总体|整体|汇总|总结|概览", q) and not re.search("哪台|最高|最低", q):
        return "overview"
    if re.search("MTTR|维修时长|修复时长|长停机|伺服|SERVO_ALARM", q):
        if re.search(
            "哪台|排名|排行|最高|最低|最长|最短|最大|最小|LOWEST|HIGHEST|偏高|特别高|为什么|故障设备|长停机|伺服|SERVO_ALARM",
            q,
        ):
            return "equipment"
        return "overview"
    if re.search("帕累托|PARETO|主要停机|停机原因|停机时长排名", q):
        return "pareto"
    if re.search("异常|下降|根因|骤降|预警|排障|诊断|下滑|偏低", q):
        return "anomaly"
    if re.search("缺陷|报废|空洞|冷焊|桥连|缺件|DEFECT", q):
        return "quality"
    if re.search("OEE|FPY|MTBF|KPI|指标|良率|可用率|性能率", q):
        return "overview"
    if "SOP" in q or "规程" in q:
        return "sop"
    raise ValueError("未识别分析目标，请指定 KPI、停机原因、异常、质量缺陷或 SOP。")


def validated_request(catalog, question, context):
    ctx = {
        k: str(v).strip().upper() if v and k.endswith(("_id", "_code")) else v
        for k, v in (context or {}).items()
    }
    custom = _extract_custom_sql(question)
    bounds = catalog.get_date_bounds()
    if custom and not ctx.get("intent"):
        return ParsedRequest("custom_sql", None, None, None, None, *bounds, 0, custom_sql=custom)
    start, end, days = _window(question, ctx, bounds)
    q = question.upper().strip()
    factory, line, product, equipment = _dimensions(catalog, q, ctx, catalog.get_filter_options())
    both = ("白班" in q and "夜班" in q) or bool(
        re.search("白夜班|班次断层|班次对比|DAY VS NIGHT|SHIFT GAP", q)
    )
    shift = ctx.get("shift_code")
    if not ctx.get("intent"):
        if both:
            shift = None
        elif "夜班" in q or "NIGHT" in q:
            shift = "NIGHT"
        elif "白班" in q or "DAY SHIFT" in q:
            shift = "DAY"
    if shift not in (None, "DAY", "NIGHT"):
        raise ValueError("未知班次。")
    intent = _intent(re.sub(r"\s+", "", q), ctx, equipment, both)
    low = bool(re.search(r"最低|最短|最小|最少|LOWEST|SHORTEST|\bFEWEST\b|\bLEAST\b", q))
    high = bool(re.search("最高|最长|最大|最多|HIGHEST|LONGEST", q))
    if low and high:
        raise ValueError("请一次选择一个排序方向。")
    if high and intent == "overview":
        raise ValueError("该指标暂不支持排名。")
    if low and intent != "equipment":
        raise ValueError("暂仅支持设备维修均时最低排名。")
    quality_order = None
    if intent == "quality":
        # Quantity and money can have different leaders. Do not infer one from the other.
        qty = bool(re.search(r"件数|数量|数目|个数|多少件|最常见|COUNT|QUANTITY|UNITS?|MOST COMMON", q))
        cost = bool(re.search(r"成本|金额|费用|总额|COST|EXPENSE|VALUE", q))
        if re.search(r"报废件数|报废数量|SCRAP\s+(?:COUNT|UNITS|QUANTITY)", q) and not cost:
            raise ValueError("缺陷件数和实际报废件数口径不同，请明确查询总报废件数或缺陷数量。")
        if not cost and re.search(r"最多|最常见|MOST", q):
            qty = True
        quality_order = "cost" if cost and not qty else "quantity" if qty and not cost else "both"
    return ParsedRequest(
        intent, factory, line, shift, product, start, end, days,
        equipment_id=equipment, lowest=low, quality_order=quality_order,
    )


def scope(req: ParsedRequest) -> dict[str, Any]:
    return {
        k: getattr(req, k)
        for k in ("date_start", "date_end", "factory_id", "line_id", "product_id", "shift_code")
    }
