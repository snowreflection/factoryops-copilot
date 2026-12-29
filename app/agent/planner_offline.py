"""Offline decision rules. Templates describe observations, never inferred causes."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from app.agent.request import ParsedRequest, scope
from app.agent.tools import ToolRegistry


def _fmt_pct(ratio: Any) -> str:
    if ratio is None:
        return "N/A"
    return f"{float(ratio) * 100.0:.2f}%"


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
                    "preview_rows": res["rows"] if res["kind"] == "sql" else res["rows"][:5],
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

        def finish(summary, keywords=None, *, category=None, codes=None):
            actions = []
            if keywords:
                sop, ids = call_tool(
                    "按问题或实际查询结果检索模拟 SOP。",
                    "search_sop_kb",
                    {"query": keywords, "top_k": 3, "category": category, "required_tags": codes},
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
            definitions = any(name in question.lower() for name in ("oee", "fpy", "mttr", "mtbf", "kpi"))
            return finish(
                "以下是模拟知识库匹配的条款，仅供演示。",
                question,
                category="Governance" if definitions else None,
            )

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
                codes=[event["reason_code"]],
            )

        if req.intent in ("overview", "cost", "prior", "baseline"):
            rows, ref = fetch("query_kpi_summary", "汇总当期指标，并检查紧邻上期的数据覆盖。")
            cur = next((r for r in rows if r["period_bucket"] == "CURRENT"), None)
            if not cur:
                return empty(ref)
            if req.intent == "cost":
                return finish(
                    f"报废成本合计 ¥{cur['total_scrap_cost']:,.2f}，报废 {cur['scrap_units']} 件 {ref}。"
                )
            if req.intent in ("prior", "baseline"):
                label = "紧邻上期"
                if req.intent == "prior":
                    previous = next((r for r in rows if r["period_bucket"] == "PREVIOUS"), None)
                    if not previous:
                        return finish(
                            f"同范围上期对照样本不足，无法计算环比。上期覆盖 {cur['previous_covered_days']}/{req.recent_days} 天 {ref}。"
                        )
                    comparison = previous["oee"]
                    other_ref = ref
                else:
                    label = "历史基线"
                    first, _ = self.registry.catalog.get_date_bounds()
                    if req.date_start <= first:
                        return finish(f"无历史基线，无法判定变化 {ref}。")
                    # Re-aggregate all earlier runs at the requested grain, even across multiple lines.
                    prior_end = (date.fromisoformat(req.date_start) - timedelta(days=1)).isoformat()
                    past, other_ref = fetch(
                        "query_kpi_summary",
                        "汇总窗口起点前的同范围全部历史。",
                        date_start=first,
                        date_end=prior_end,
                    )
                    comparison = next((r["oee"] for r in past if r["period_bucket"] == "CURRENT"), None)
                    if comparison is None:
                        return finish(f"历史基线样本不足 {other_ref}。")
                return finish(
                    f"当期 OEE {_fmt_pct(cur['oee'])} {ref}，{label} {_fmt_pct(comparison)} {other_ref}，"
                    f"变化 {(cur['oee'] - comparison) * 100:+.2f} pp。"
                )
            findings.append(
                f"A {_fmt_pct(cur['availability'])}，P {_fmt_pct(cur['performance'])}，"
                f"节拍加权 Q {_fmt_pct(cur['quality_oee'])}。设备故障 {cur['equipment_failures']} 次，"
                f"MTTR {minutes(cur['mttr_min'])}，MTBF {minutes(cur['mtbf_min'])} {ref}。"
            )
            return finish(
                f"OEE {_fmt_pct(cur['oee'])}，计件 FPY {_fmt_pct(cur['quality_fpy'])} {ref}。",
                "OEE FPY MTTR 口径",
                category="Governance",
            )

        if req.intent == "equipment":
            rows, ref = fetch(
                "rank_equipment_reliability",
                "核对指定设备或按设备比较故障均时和样本量。",
                equipment_id=req.equipment_id,
            )
            if not rows:
                return finish(f"{req.equipment_id or '当前范围'} 无非计划停机样本，无法计算 MTTR {ref}。")
            machines = [r for r in rows if r["failures"]]
            direction = "最低" if req.lowest else "最高"
            if not req.equipment_id:
                stop = min(rows, key=lambda r: r["avg_stop_min"] if req.lowest else -r["avg_stop_min"])
                findings.append(
                    f"若统计全部非计划停机，均时{direction}为 {stop['equipment_id']}，"
                    f"{stop['avg_stop_min']:.2f} 分钟，{stop['unplanned_events']} 次 {ref}。"
                )
            if not machines:
                return finish(f"{req.equipment_id or '当前范围'} 没有设备故障，无法计算 MTTR {ref}。")
            # Exclude NULL means before ordering. Use the same unrounded values in both directions.
            top = min(
                machines, key=lambda r: (r["mttr_min"] if req.lowest else -r["mttr_min"], r["equipment_id"])
            )
            prefix = "设备故障 MTTR " + direction + "为 " if not req.equipment_id else "设备 MTTR · "
            summary = (
                f"{prefix}{top['equipment_id']}（{top['line_id']}），"
                f"{top['mttr_min']:.2f} 分钟，样本 {top['failures']} 次 {ref}。"
            )
            if top["failures"] < 3:
                findings.append("样本不足三次，均时仅描述本期观测。")
            if not req.equipment_id:
                kpis, kref = fetch(
                    "query_kpi_summary", "对照设备所属产线的故障均时。", line_id=top["line_id"]
                )
                line = next(r for r in kpis if r["period_bucket"] == "CURRENT")
                findings.append(f"所属产线的设备故障 MTTR {minutes(line['mttr_min'])} {kref}。")
            codes = top["repair_codes"].split(",")
            return finish(summary, " ".join(codes), category="Equipment", codes=codes)

        if req.intent in ("pareto", "quality"):
            quality = req.intent == "quality"
            rows, ref = fetch(
                "analyze_quality_defects" if quality else "analyze_downtime_pareto",
                "读取缺陷件数与报废金额。" if quality else "按非计划停机时长排序。",
            )
            if not rows:
                return empty(ref)
            if quality:
                by_quantity = sorted(rows, key=lambda r: (-r["total_defect_qty"], r["defect_code"]))
                by_cost = sorted(rows, key=lambda r: (-r["total_scrap_cost"], r["defect_code"]))
                if req.quality_order == "quantity":
                    primary = by_quantity
                    summary = f"缺陷件数最高的是 {primary[0]['defect_code']}（{primary[0]['total_defect_qty']} 件）{ref}。"
                elif req.quality_order == "cost":
                    primary = by_cost
                    summary = f"报废成本最高的缺陷为 {primary[0]['defect_code']} {ref}。"
                else:
                    primary = by_quantity
                    summary = (
                        f"缺陷件数最高的是 {by_quantity[0]['defect_code']}（{by_quantity[0]['total_defect_qty']} 件）；"
                        f"报废成本最高的缺陷为 {by_cost[0]['defect_code']}（¥{by_cost[0]['total_scrap_cost']:,.2f}）{ref}。"
                    )
                findings.extend(
                    f"{r['defect_code']} · {r['total_defect_qty']} 件，报废 ¥{r['total_scrap_cost']:,.2f} {ref}"
                    for r in primary[:3]
                )
                leader_codes = [primary[0]["defect_code"]]
                if req.quality_order == "both" and by_cost[0]["defect_code"] not in leader_codes:
                    leader_codes.append(by_cost[0]["defect_code"])
                return finish(summary, " ".join(leader_codes), codes=leader_codes)
            findings.extend(
                f"{r['reason_code']} · {r['total_minutes']} 分钟，{r['share_pct']}%，"
                f"主要设备 {r['top_equipment_id']} {ref}"
                for r in rows[:3]
            )
            return finish(
                f"非计划停机耗时最多的是 {rows[0]['reason_code']} {ref}。",
                rows[0]["reason_code"],
                codes=[rows[0]["reason_code"]],
            )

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
        if target["severity"] == "INSUFFICIENT_DATA":
            return finish(f"{line_id} 样本不足，缺少历史基线、两班对照和设备维修样本，无法评估 {ref}。")
        if req.intent == "shift" and not target["gap_level"]:
            return finish(f"未发现达到 5 pp 阈值的夜班落差 {ref}。")
        if target["severity"] == "NORMAL":
            return finish(f"未发现达到预警阈值的异常，停止归因 {ref}。")
        if not (context_filters or {}).get("intent") and ("下降" in question or "骤降" in question):
            if not target["drop_level"]:
                return finish(f"未发现可确认的 OEE 下滑预警 {ref}。")
        for row in rows:
            if row["line_id"] != line_id and row["severity"] in ("WARNING", "CRITICAL"):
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
            codes=keywords,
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
