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


def _window(question, ctx, bounds):
    """Resolve one inclusive interval. A single date plus N days is an end anchor."""
    first, last = map(date.fromisoformat, bounds)
    dates = [date.fromisoformat(d) for d in re.findall(r"\d{4}-\d{2}-\d{2}", question)]
    durations = re.findall(r"(\d+)\s*(?:天|days?\b|d\b)", question, re.I)
    if len(dates) > 2 or len(durations) > 1 or (len(dates) == 2 and durations):
        raise ValueError("请一次查询一个日期区间。")
    if re.search(
        r"同比|去年|[上本下这]个?[月周]|昨天|今天|今年|季度|\d+[年月]|[一二三四五六七八九十]+天|近\S{0,3}[周月]",
        question,
    ):
        raise ValueError("请使用 YYYY-MM-DD 起止日期或近 N 天。")
    end = dates[-1] if dates else date.fromisoformat(ctx.get("date_end") or str(last))
    if durations:
        days = int(durations[0])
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
        return "shift"
    if re.search(r"哪台|设备排名|设备排行", q) and "MTTR" not in q and not re.search("维修时长|修复时长", q):
        raise ValueError("设备排名请指定 MTTR。")
    if re.search("报废(?:成本|金额|费用)|报废总额", q) and not re.search(
        "缺陷|排[名行]|最高|最低|最多|最少", q
    ):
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
    if re.search("缺陷|报废|空洞|冷焊|桥连|缺件", q):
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
    low = bool(re.search("最低|最短|最小|最少|LOWEST|SHORTEST", q))
    high = bool(re.search("最高|最长|最大|最多|HIGHEST|LONGEST", q))
    if low and high:
        raise ValueError("请一次选择一个排序方向。")
    if high and intent == "overview":
        raise ValueError("该指标暂不支持排名。")
    if low and intent != "equipment":
        raise ValueError("暂仅支持设备维修均时最低排名。")
    return ParsedRequest(
        intent, factory, line, shift, product, start, end, days, equipment_id=equipment, lowest=low
    )


def scope(req: ParsedRequest) -> dict[str, Any]:
    return {
        k: getattr(req, k)
        for k in ("date_start", "date_end", "factory_id", "line_id", "product_id", "shift_code")
    }
