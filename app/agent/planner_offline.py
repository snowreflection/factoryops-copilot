"""Offline decision rules. Templates describe observations, never inferred causes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from app.agent.tools import ToolRegistry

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


def _fmt_pct(ratio: Any) -> str:
    if ratio is None:
        return "N/A"
    return f"{float(ratio) * 100.0:.2f}%"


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


def parse_question(
    question: str,
    context_filters: dict[str, Any] | None,
    date_bounds: tuple[str, str],
) -> ParsedRequest:
    """Extract entities, time window, and analytical intent from a user question."""
    ctx = dict(context_filters or {})
    q_low = question.lower().strip()
    q_compact = re.sub(r"\s+", "", q_low)
    min_d_str, max_d_str = date_bounds
    min_d = date.fromisoformat(min_d_str)
    max_d = date.fromisoformat(max_d_str)

    # 1. Custom SQL detection first
    custom_sql = _extract_custom_sql(question)

    # 2. Extract line_id & factory_id (question overrides dashboard context)
    line_id: str | None = None
    line_match = _LINE_ID_RE.search(question)
    if line_match:
        line_id = line_match.group(0).upper()
    else:
        for aliases, canonical in _LINE_ALIASES:
            if any(alias in q_compact for alias in aliases):
                line_id = canonical
                break

    factory_id: str | None = None
    fac_match = _FACTORY_ID_RE.search(question)
    if fac_match:
        factory_id = fac_match.group(0).upper()
    elif "苏州" in question or "suzhou" in q_low:
        factory_id = "PLT-SZ"
    elif "无锡" in question or "wuxi" in q_low:
        factory_id = "PLT-WX"
    elif "成都" in question or "chengdu" in q_low:
        factory_id = "PLT-CD"

    # Fall back to dashboard context filters only when question didn't specify scope
    if not line_id and not factory_id and "全厂" not in question:
        if ctx.get("line_id"):
            line_id = str(ctx["line_id"]).strip().upper() or None
        if ctx.get("factory_id"):
            factory_id = str(ctx["factory_id"]).strip().upper() or None

    # 3. Extract shift filter (keep None when comparing day vs night)
    is_shift_comparison = any(
        kw in q_low
        for kw in ("白夜班", "白班和夜班", "白班与夜班", "班次断层", "班次对比", "day vs night", "shift gap")
    )
    shift_code: str | None = None
    if "白班" in question and "夜班" in question:
        is_shift_comparison = True
    if not is_shift_comparison:
        if "夜班" in question or "night" in q_low:
            shift_code = "NIGHT"
        elif "白班" in question or "day shift" in q_low:
            shift_code = "DAY"
        elif ctx.get("shift_code"):
            shift_code = str(ctx["shift_code"]).strip().upper() or None

    product_id = str(ctx["product_id"]).strip().upper() if ctx.get("product_id") else None

    sku = re.search(r"PRD-[A-Z0-9-]+", question, re.I)
    if sku:
        product_id = sku.group().upper()

    # Explicit dates or days override the slicer. Keep one inclusive window for every tool.
    dates = re.findall(r"\d{4}-\d{2}-\d{2}", question)
    if len(dates) > 2:
        raise ValueError("每次仅支持一个日期区间。")
    end_d = date.fromisoformat(dates[-1] if dates else ctx.get("date_end") or max_d_str)
    match = re.search(r"(?:近|过去)\s*(\d+)\s*天|last\s*(\d+)\s*days?|\b(\d+)d\b", q_low)
    if dates:
        start_d = date.fromisoformat(dates[0])
    elif match:
        days = int(next(g for g in match.groups() if g))
        if not 1 <= days <= 90:
            raise ValueError("请选择 1 到 90 天。")
        start_d = end_d - timedelta(days=days - 1)
    elif ctx.get("date_start"):
        start_d = date.fromisoformat(ctx["date_start"])
    else:
        start_d = max(min_d, end_d - timedelta(days=13))
    if not min_d <= start_d <= end_d <= max_d:
        raise ValueError(f"日期超出模拟范围 {min_d_str} 至 {max_d_str}。")
    date_start, date_end = start_d.isoformat(), end_d.isoformat()
    recent_days = (end_d - start_d).days + 1

    if ctx.get("intent") not in (None, "anomaly", "event"):
        raise ValueError("不支持的下钻类型。")
    if ctx.get("intent") == "anomaly":
        intent = "anomaly"
        shift_code = ctx.get("shift_code") or None
    elif ctx.get("intent") == "event":
        if not ctx.get("event_id"):
            raise ValueError("工单下钻需要事件编号。")
        intent = "event"
        shift_code = ctx.get("shift_code") or None
    elif custom_sql:
        intent = "custom_sql"
    elif any(
        k in q_low for k in ("定义", "口径", "公式", "怎么算", "如何计算", "标准作业", "交接清单", "smed")
    ):
        intent = "sop"
    elif is_shift_comparison or ("夜班" in question and "低于白班" in question):
        intent = "shift"
    elif (
        any(k in q_low for k in ("总览", "总体", "整体", "汇总", "总结", "概览", "是多少", "多少%"))
        and "哪台" not in question
    ):
        intent = "overview"
    elif any(
        k in q_low for k in ("mttr", "维修时长", "修复时长", "长停机", "伺服", "servo_alarm", "哪台设备")
    ):
        intent = "equipment"
    elif any(k in q_low for k in ("帕累托", "pareto", "主要停机", "停机原因", "停机时长排名")):
        intent = "pareto"
    elif any(k in q_low for k in ("异常", "oee", "下降", "根因", "骤降")):
        intent = "anomaly"
    elif any(k in q_low for k in ("缺陷", "报废", "成本", "空洞", "冷焊", "桥连", "缺件")):
        intent = "quality"
    elif "sop" in q_low or "规程" in question:
        intent = "sop"
    elif any(k in q_low for k in ("fpy", "mtbf", "kpi", "指标", "良率", "可用率", "性能率")):
        intent = "overview"
    else:
        raise ValueError("未识别分析目标，请指定 KPI、停机原因、异常、质量缺陷或 SOP。")

    return ParsedRequest(
        intent=intent,
        factory_id=factory_id,
        line_id=line_id,
        shift_code=shift_code,
        product_id=product_id,
        date_start=date_start,
        date_end=date_end,
        recent_days=recent_days,
        custom_sql=custom_sql,
    )


def scope(req: ParsedRequest) -> dict[str, Any]:
    return {
        k: getattr(req, k)
        for k in ("date_start", "date_end", "factory_id", "line_id", "product_id", "shift_code")
    }


def validated_request(catalog, question, context):
    req = parse_question(question, context, catalog.get_date_bounds())
    if req.intent == "custom_sql":
        return req
    dims = catalog.get_filter_options()
    owners = {r["line_id"]: r["factory_id"] for r in dims["lines"]}
    if len(set(_LINE_ID_RE.findall(question.upper()))) > 1:
        raise ValueError("请一次选择一条产线，或取消产线范围。")
    if (
        len(set(_FACTORY_ID_RE.findall(question.upper()))) > 1
        or sum(city in question for city in ("苏州", "无锡", "成都")) > 1
    ):
        raise ValueError("请一次选择一个工厂，或查询全厂。")
    if not req.line_id and re.search(r"\d+号线", question):
        raise ValueError("请确认工厂及产线编号。")
    if req.line_id and req.line_id not in owners:
        raise ValueError("未知产线，请按看板中的产线编号查询。")
    if req.factory_id and req.factory_id not in owners.values():
        raise ValueError("未知工厂，请确认工厂编号。")
    if req.line_id:
        if req.factory_id and req.factory_id != owners[req.line_id]:
            raise ValueError("产线与工厂不匹配。")
        req.factory_id = owners[req.line_id]
    if req.product_id and req.product_id not in {r["product_id"] for r in dims["products"]}:
        raise ValueError("未知产品，请确认产品编号。")
    if req.shift_code not in (None, "DAY", "NIGHT"):
        raise ValueError("未知班次。")
    return req


class OfflineReactPlanner:
    """Runs a bounded diagnostic workflow, with data-dependent branches and citations."""

    def __init__(self, registry: ToolRegistry) -> None:
        self.registry = registry

    def run(
        self,
        question: str,
        req: ParsedRequest,
        context_filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        sql_counter = 0
        sop_counter = 0

        def call_tool(
            thought: str, tool_name: str, arguments: dict[str, Any]
        ) -> tuple[dict[str, Any], list[str]]:
            """Execute one tool, append to ReAct trace, and allocate [SQL#N] / [SOP#N] IDs."""
            nonlocal sql_counter, sop_counter
            res = self.registry.execute(tool_name, arguments)
            step_no = len(steps) + 1
            evidence_ids: list[str] = []

            if res["ok"] and res["kind"] == "sql":
                sql_counter += 1
                eid = f"SQL#{sql_counter}"
                evidence_ids.append(eid)
                citations.append(
                    {
                        "id": eid,
                        "kind": "sql",
                        "sql_id": res["sql_id"],
                        "title": res["title"],
                        "detail": (
                            f"工具 `{tool_name}` 命中 {res['row_count']} 行（{res['latency_ms']} ms），"
                            f"参数={res['arguments']}"
                        ),
                    }
                )
            elif res["ok"] and res["kind"] == "sop":
                for hit in res["rows"]:
                    sop_counter += 1
                    eid = f"SOP#{sop_counter}"
                    evidence_ids.append(eid)
                    citations.append(
                        {
                            "id": eid,
                            "kind": "sop",
                            "doc_id": hit["doc_id"],
                            "section_id": hit["section_id"],
                            "title": f"{hit['doc_id']} · {hit['doc_title']} — {hit['section_title']}",
                            "snippet": hit["snippet"],
                        }
                    )

            steps.append(
                {
                    "step_no": step_no,
                    "thought": thought,
                    "tool_name": tool_name,
                    "arguments": res["arguments"],
                    "evidence_id": ", ".join(evidence_ids) if evidence_ids else None,
                    "sql_id": res["sql_id"],
                    "row_count": res["row_count"],
                    "latency_ms": res["latency_ms"],
                    "ok": bool(res["ok"]),
                    "error": res.get("error"),
                    "preview_rows": res["rows"][:5],
                }
            )
            return res, evidence_ids

        if req.intent == "custom_sql":
            return self._handle_custom_sql(question, req, call_tool, steps, citations)

        filters = scope(req)
        period = f"{req.date_start} 至 {req.date_end}"
        labels = " / ".join(v for k, v in filters.items() if not k.startswith("date") and v)
        findings = [f"分析范围 · {period} · {labels or '全部工厂'}"]
        if req.intent == "shift":
            findings.append("班次比较同时查询白班与夜班。")

        def finish(summary, keywords=None):
            actions = []
            if keywords:
                sop, ids = call_tool(
                    "按问题或实际查询结果检索模拟 SOP。", "search_sop_kb", {"query": keywords, "top_k": 3}
                )
                actions = _format_sop_actions(sop["rows"], ids)
                if not ids:
                    summary += " 未找到可引用规程，暂停给出处置建议。"
            return self._pack_response(
                summary,
                findings,
                actions,
                steps,
                citations,
                ["全厂近14天哪些产线存在异常？", "近30天哪台设备的 MTTR 最高？", "OEE 和 FPY 口径是什么？"],
            )

        def fetch(name, purpose, **extra):
            result, ids = call_tool(purpose, name, {**filters, **extra})
            if not result["ok"]:
                raise ValueError("工具查询失败，无法得出结论。")
            return result["rows"], f"[{ids[0]}]"

        def empty(ref):
            return finish(f"当前筛选范围无数据，无法诊断。请核对日期和产品。{ref}")

        if req.intent == "sop":
            findings.clear()
            return finish("以下是模拟知识库匹配的条款，仅供演示。", question)

        if req.intent == "event":
            ctx = context_filters or {}
            rows, ref = fetch("lookup_event", "核对下钻工单和设备。", event_id=ctx.get("event_id"))
            if not rows:
                return empty(ref)
            event = rows[0]
            return finish(
                f"{event['work_order_no']} · {event['event_date']} · {event['equipment_id']} "
                f"{event['reason_code']}，停机 {event['duration_minutes']} 分钟 {ref}。",
                event["reason_code"] + " " + event["reason_label"],
            )

        if req.intent == "overview":
            rows, ref = fetch("query_kpi_summary", "汇总当前切片的生产和设备指标。")
            cur = next((r for r in rows if r["period_bucket"] == "CURRENT"), None)
            if not cur:
                return empty(ref)
            findings.append(
                f"A {_fmt_pct(cur['availability'])}，P {_fmt_pct(cur['performance'])}，"
                f"节拍加权 Q {_fmt_pct(cur['quality_oee'])}。设备故障 {cur['equipment_failures']} 次，"
                f"MTTR {minutes(cur['mttr_min'])}，MTBF {minutes(cur['mtbf_min'])} {ref}。"
            )
            return finish(
                f"OEE {_fmt_pct(cur['oee'])}，计件 FPY {_fmt_pct(cur['quality_fpy'])} {ref}。",
                "OEE FPY MTTR 口径",
            )

        if req.intent == "equipment":
            rows, ref = fetch("rank_equipment_reliability", "跨所有符合条件的设备按故障维修均值排名。")
            if not rows:
                return empty(ref)
            stop = min(rows, key=lambda r: r["stop_rank"])
            findings.append(
                f"若统计全部非计划停机，均时最高为 {stop['equipment_id']}，"
                f"{stop['avg_stop_min']:.2f} 分钟，{stop['unplanned_events']} 次 {ref}。"
            )
            top = rows[0]
            if not top["failures"]:
                return finish(f"该范围没有设备故障，无法计算 MTTR {ref}。")
            summary = (
                f"设备故障 MTTR 最高为 {top['equipment_id']}（{top['line_id']}），"
                f"{top['mttr_min']:.2f} 分钟，样本 {top['failures']} 次 {ref}。"
            )
            if top["failures"] < 3:
                findings.append("样本不足三次，排名仅描述本期观测。")
            kpis, kref = fetch(
                "query_kpi_summary", "对照该设备所在产线，不把产线均值当成设备均值。", line_id=top["line_id"]
            )
            line = next(r for r in kpis if r["period_bucket"] == "CURRENT")
            findings.append(f"所属产线的设备故障 MTTR {minutes(line['mttr_min'])} {kref}。")
            return finish(summary, f"{top['equipment_id']} {top['equipment_name']} MTTR")

        if req.intent in ("pareto", "quality"):
            quality = req.intent == "quality"
            rows, ref = fetch(
                "analyze_quality_defects" if quality else "analyze_downtime_pareto",
                "按报废金额或非计划停机时长排序。",
            )
            if not rows:
                return empty(ref)
            if quality:
                rows.sort(key=lambda r: -r["total_scrap_cost"])
                findings.extend(
                    f"{r['defect_code']} · {r['total_defect_qty']} 件，报废 ¥{r['total_scrap_cost']:,.2f} {ref}"
                    for r in rows[:3]
                )
                return finish(
                    f"报废成本最高的缺陷为 {rows[0]['defect_code']} {ref}。", rows[0]["defect_code"]
                )
            findings.extend(
                f"{r['reason_code']} · {r['total_minutes']} 分钟，{r['share_pct']}%，"
                f"主要设备 {r['top_equipment_id']} {ref}"
                for r in rows[:3]
            )
            return finish(f"非计划停机耗时最多的是 {rows[0]['reason_code']} {ref}。", rows[0]["reason_code"])

        # A normal line, missing baseline or missing shift cannot support a causal diagnosis.
        rows, ref = fetch("detect_line_anomalies", "检查选定期间与此前基线，验证提问前提。")
        if not rows:
            return empty(ref)
        target = rows[0]
        if req.intent == "shift":
            comparable = [r for r in rows if r["shift_gap_pp"] is not None]
            if not comparable:
                return finish(f"缺少可比较的白班或夜班记录 {ref}。")
            target = max(comparable, key=lambda r: r["shift_gap_pp"])
        line_id = target["line_id"]
        delta, gap = target["oee_drop_pp"], target["shift_gap_pp"]
        baseline = "无历史基线，无法判定降幅" if delta is None else f"较历史基线 {delta:+.2f} pp"
        findings.append(f"{line_id} 近期 OEE {_fmt_pct(target['recent_oee'])}，{baseline} {ref}。")
        if gap is not None:
            findings.append(f"白班减夜班 {gap:+.2f} pp {ref}。")
        if req.intent == "shift" and not target["gap_level"]:
            return finish(f"未发现达到 5 pp 阈值的夜班落差 {ref}。")
        if target["severity"] == "NORMAL":
            return finish(f"未发现达到预警阈值的异常，停止归因 {ref}。")
        if not (context_filters or {}).get("intent") and ("下降" in question or "骤降" in question):
            if not target["drop_level"]:
                return finish(f"未发现可确认的 OEE 下滑预警 {ref}。")
        for row in rows:
            if row["line_id"] != line_id and row["severity"] != "NORMAL":
                findings.append(f"另有 {row['line_id']} · {row['anomaly_type']} {ref}。")
        filters["line_id"] = line_id
        if req.intent == "shift" or target["anomaly_type"] == "NIGHT_SHIFT_GAP":
            filters["shift_code"] = "NIGHT"
            findings.append("以下停机与缺陷仅展开目标产线夜班。")
        lost, loss_ref = fetch("analyze_downtime_pareto", "查目标线非计划停机时长分布。")
        defects, defect_ref = fetch("analyze_quality_defects", "检查同期缺陷构成，不用占比推断增幅。")
        keywords = []
        if lost:
            r = lost[0]
            keywords.extend([r["reason_code"], r["reason_label"]])
            findings.append(
                f"耗时首位 {r['reason_code']} · {r['top_equipment_id']}，"
                f"{r['total_minutes']} 分钟，占 {r['share_pct']}% {loss_ref}。"
            )
        for r in defects[:2]:
            keywords.append(r["defect_code"])
            findings.append(
                f"{r['defect_code']} · {r['total_defect_qty']} 件，占 {r['share_pct']}% {defect_ref}。"
            )
        return finish(
            f"{line_id} · {target['severity']} · {target['anomaly_type']} {ref}。"
            "同期停机与缺陷提供排查线索，因果关系待核实。",
            " ".join(keywords),
        )

    def _handle_custom_sql(
        self,
        question: str,
        req: ParsedRequest,
        call_tool: Any,
        steps: list[dict[str, Any]],
        citations: list[dict[str, Any]],
    ) -> dict[str, Any]:
        res, eids = call_tool(
            "识别到用户提供的自定义 SQL 查询，交由只读 SQL 沙箱校验并执行。",
            "run_safe_readonly_sql",
            {"sql": req.custom_sql or question},
        )
        if not res["ok"]:
            return {
                "status": "refused",
                "sections": {
                    "summary": f"只读 SQL 沙箱已拦截该查询：{res['error']}",
                    "findings": [f"拦截错误码：`{res.get('error_code', 'SQL_GUARD')}`"],
                    "actions": [
                        "请仅提交以 `SELECT` 或 `WITH` 开头的单条只读查询，且仅访问允许的星型模型表/视图（`dim_*`、`fact_*`、`v_*`）。"
                    ],
                },
                "answer": f"### 安全护栏拦截\n\n{res['error']}\n\n请改用合法的只读 `SELECT` / `WITH` 查询，或在看板中直接提问业务排障问题。",
                "steps": steps,
                "citations": citations,
                "followups": [
                    "帮我诊断苏州 L-SZ-02 最近 14 天 OEE 下降的根因",
                    "近 30 天全厂非计划停机 80/20 帕累托原因有哪些？",
                    "OEE、FPY、MTBF 和 MTTR 的加权计算口径是什么？",
                ],
            }

        eid = eids[0]
        rows = res["rows"]
        findings = [
            f"只读沙箱执行成功，共返回 {res['row_count']} 行结果，耗时 {res['latency_ms']} ms [{eid}]。"
        ]
        if rows:
            first_row_preview = ", ".join(f"{k}={v}" for k, v in list(rows[0].items())[:6])
            findings.append(f"首行结果样例：{first_row_preview} [{eid}]。")
        if res.get("truncated"):
            findings.append(f"结果集已按沙箱安全上限截断为 {res['row_count']} 行 [{eid}]。")

        summary = f"自定义只读 SQL 已在沙箱中安全执行并返回 {res['row_count']} 行结果 [{eid}]。"
        actions = ["如需进一步结合维修标准排查根因，可基于结果中的产线或故障码继续追问。"]
        return self._pack_response(
            summary=summary,
            findings=findings,
            actions=actions,
            steps=steps,
            citations=citations,
            followups=[
                "请帮我检测全厂近期有哪些异常产线",
                "分析苏州 L-SZ-02 的停机原因与对应维修 SOP",
                "对比无锡 L-WX-01 的白夜班 OEE 差异",
            ],
        )

    @staticmethod
    def _pack_response(
        summary: str,
        findings: list[str],
        actions: list[str],
        steps: list[dict[str, Any]],
        citations: list[dict[str, Any]],
        followups: list[str],
    ) -> dict[str, Any]:
        lines = [
            "### 结论摘要",
            summary,
            "",
            "### 关键数据依据",
            *[f"- {item}" for item in findings],
            "",
            "### 模拟 SOP 参考",
            *[f"- {item}" for item in actions],
        ]
        return {
            "status": "completed",
            "sections": {
                "summary": summary,
                "findings": findings,
                "actions": actions,
            },
            "answer": "\n".join(lines),
            "steps": steps,
            "citations": citations,
            "followups": followups,
        }


def minutes(value):
    return "无可用样本" if value is None else f"{value:.1f} 分钟"


def _format_sop_actions(sop_rows: list[dict[str, Any]], sop_eids: list[str]) -> list[str]:
    if not sop_rows:
        return ["未检索到直接匹配的 SOP 条款，建议现场由工艺与设备工程师联合复核停机日志。"]
    actions: list[str] = []
    for row, eid in zip(sop_rows, sop_eids):
        actions.append(f"**{row['doc_id']} · {row['section_title']}**：{row['snippet']} [{eid}]")
    return actions
