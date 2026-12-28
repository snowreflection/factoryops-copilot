"""Optional OpenAI-compatible Function Calling planner (`llm_function_calling`).

Activated ONLY when LLM_API_KEY + LLM_BASE_URL + LLM_MODEL are configured in `.env`.
Executes up to 5 rounds of tool_calls against the shared `ToolRegistry` used by
the offline planner, assigns `[SQL#N]` and `[SOP#N]` evidence IDs, and raises
`LlmPlannerError` on network/API/timeout errors so `AgentOrchestrator` can fall back
cleanly to `offline_react`.
"""

from __future__ import annotations

import json
import re

from typing import Any

import httpx

from app.agent.request import ParsedRequest, scope
from app.agent.planner_offline import _fmt_pct, minutes
from app.agent.tools import ToolRegistry
from app.config import Settings

MAX_LLM_ROUNDS = 5

SYSTEM_PROMPT = (
    "You are FactoryOps Copilot, an expert manufacturing operations analytics and troubleshooting assistant "
    "working on a local SIMULATED factory database (seed=20261228).\n"
    "Rules:\n"
    "1. Always ground numeric facts in tool outputs and cite exact evidence tags like [SQL#1], [SQL#2].\n"
    "2. For troubleshooting or KPI definition questions, also call search_sop_kb and cite [SOP#1], [SOP#2].\n"
    "3. Never fabricate numbers or claim data comes from a real enterprise.\n"
    "4. Select evidence by returning only [SQL#N] [SOP#N] tags. The server renders all facts. "
    "Use named queries only, with the supplied scope. Never generate SQL."
)


class LlmPlannerError(RuntimeError):
    """Raised when the optional remote/local OpenAI-compatible LLM fails or times out."""


class LlmFunctionCallingPlanner:
    """OpenAI-compatible `/chat/completions` multi-turn Function Calling loop."""

    def __init__(
        self,
        settings: Settings,
        registry: ToolRegistry,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.registry = registry
        self._injected_client = http_client

    def run(
        self,
        question: str,
        req: ParsedRequest,
    ) -> dict[str, Any]:
        if not self.settings.llm_enabled:
            raise LlmPlannerError("LLM 未配置完整（缺少 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）。")

        endpoint = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "Content-Type": "application/json",
        }

        # Specialized comparisons, direct lookups and definitions have deterministic renderers.
        if req.intent not in ("equipment", "anomaly", "overview") or req.equipment_id or req.lowest:
            raise LlmPlannerError("此查询由本地专用口径处理。")
        expected = scope(req)
        user_prompt = question + "\nQuery scope: " + json.dumps(expected)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        sql_counter = 0
        sop_counter = 0
        tools_payload = [
            t
            for t in self.registry.openai_tools_schema()
            if t["function"]["name"] not in {"run_safe_readonly_sql", "lookup_event"}
        ]

        client = self._injected_client or httpx.Client(timeout=self.settings.llm_timeout_seconds)
        owns_client = self._injected_client is None

        try:
            final_text = ""
            for round_idx in range(1, MAX_LLM_ROUNDS + 1):
                payload = {
                    "model": self.settings.llm_model,
                    "messages": messages,
                    "tools": tools_payload,
                    "tool_choice": "auto",
                    "temperature": 0.1,
                }
                try:
                    resp = client.post(endpoint, headers=headers, json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    raise LlmPlannerError(f"LLM API 请求失败（第 {round_idx} 轮）：{exc}") from exc

                choices = data.get("choices") or []
                if not choices:
                    raise LlmPlannerError("LLM 响应缺少 choices 字段。")
                message = choices[0].get("message") or {}
                tool_calls = message.get("tool_calls") or []

                if not tool_calls:
                    final_text = str(message.get("content") or "").strip()
                    break

                messages.append(
                    {
                        "role": "assistant",
                        "content": message.get("content") or "",
                        "tool_calls": tool_calls,
                    }
                )

                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    tool_name = str(fn.get("name") or "")
                    raw_args = fn.get("arguments") or "{}"
                    try:
                        parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                    except (ValueError, TypeError) as exc:
                        raise LlmPlannerError("工具参数格式错误") from exc
                    if not isinstance(parsed_args, dict) or tool_name not in {
                        t["function"]["name"] for t in tools_payload
                    }:
                        raise LlmPlannerError("无效工具或参数")
                    if tool_name == "search_sop_kb":
                        if set(parsed_args) - {"query", "category", "top_k"}:
                            raise LlmPlannerError("无效的知识库参数")
                    else:
                        # The model cannot silently expand a slicer or change the time period.
                        allowed = {**expected, "recent_days": req.recent_days, "include_planned": False}
                        if any(k not in allowed or v != allowed[k] for k, v in parsed_args.items()):
                            raise LlmPlannerError("模型请求与分析范围不一致")
                        parsed_args = expected.copy()

                    res = self.registry.execute(tool_name, parsed_args)
                    if not res["ok"] or not res["rows"]:
                        raise LlmPlannerError("工具失败或无数据")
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
                                "detail": f"工具 `{tool_name}` 返回 {res['row_count']} 行（{res['latency_ms']} ms）",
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
                                    "category": hit["category"],
                                    "tags": [t.strip() for t in hit["tags"].split(",")],
                                }
                            )

                    steps.append(
                        {
                            "step_no": len(steps) + 1,
                            "thought": f"第 {round_idx} 轮 · {tool_name}",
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

                    # Send bounded tool result back to the LLM with assigned evidence tags.
                    tool_msg_content = json.dumps(
                        {
                            "ok": res["ok"],
                            "evidence_ids": evidence_ids,
                            "row_count": res["row_count"],
                            "rows": res["rows"][:12],
                            "error": res.get("error"),
                        },
                        ensure_ascii=False,
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.get("id", f"call_{len(steps)}"),
                            "content": tool_msg_content,
                        }
                    )

            if not final_text:
                raise LlmPlannerError("LLM 达到最大工具调用轮次后未生成最终回答。")

            return render_evidence(req.intent, final_text, steps, citations)
        except (TypeError, KeyError, AttributeError, IndexError) as exc:
            raise LlmPlannerError("模型响应结构错误") from exc
        finally:
            if owns_client:
                client.close()


def render_evidence(intent, text, steps, citations):
    """Treat generated text as untrusted. Only use its selection of real evidence."""
    ids = set(re.findall(r"\[((?:SQL|SOP)#\d+)\]", text))
    known = {c["id"] for c in citations}
    if not ids or not ids <= known:
        raise LlmPlannerError("缺失或虚构的证据编号")
    required = {
        "anomaly": "anomaly_detection",
        "equipment": "equipment_reliability",
        "overview": "kpi_overview",
    }
    source = next(
        (
            step
            for step in steps
            if intent in required and step["sql_id"] == required[intent] and step["evidence_id"] in ids
        ),
        None,
    )
    selected = [c for c in citations if c["kind"] == "sop" and c["id"] in ids]
    if not source or not selected or {source["evidence_id"], *(c["id"] for c in selected)} != ids:
        raise LlmPlannerError("未引用所需工具的有效结果")
    row = source["preview_rows"][0]
    # Validate every cited document against structured catalog tags rather than free text.
    if intent == "anomaly" and row["drop_level"] and row["top_reason_code"] != "NONE":
        tags = {row["top_reason_code"]}
        category = None
        summary = (
            f"{row['line_id']} · {row['anomaly_type']} · OEE {_fmt_pct(row['recent_oee'])}，"
            f"较基线 {row['oee_drop_pp']:+.2f} pp，主要停机码 {row['top_reason_code']}"
        )
    elif intent == "overview" and row.get("period_bucket") == "CURRENT":
        tags = {"OEE", "FPY", "MTTR", "MTBF"}
        category = "Governance"
        summary = (
            f"OEE {_fmt_pct(row['oee'])}，计件 FPY {_fmt_pct(row['quality_fpy'])}，"
            f"设备故障 {row['equipment_failures']} 次，MTTR {minutes(row['mttr_min'])}，"
            f"MTBF {minutes(row['mtbf_min'])}，A {_fmt_pct(row['availability'])}，P {_fmt_pct(row['performance'])}"
        )
    elif intent == "equipment" and row["failures"]:
        tags = set(row["repair_codes"].split(","))
        category = "Equipment"
        summary = (
            f"{row['equipment_id']} · 设备故障 MTTR 最高 {row['mttr_min']:.2f} 分钟，{row['failures']} 次"
        )
    else:
        raise LlmPlannerError("此类结果使用本地规则复核")
    if any((category and c["category"] != category) or not tags.intersection(c["tags"]) for c in selected):
        raise LlmPlannerError("SOP 与指标或实际故障码不匹配")
    actions = [f"{c['title']} · {c['snippet']} [{c['id']}]" for c in selected]
    args = source["arguments"]
    summary = f"{args['date_start']} 至 {args['date_end']} · {summary} [{source['evidence_id']}]"
    findings = ["结论取自选定工具的实际返回值，相关性不代表因果。"]
    return {
        "status": "completed",
        "sections": {"summary": summary, "findings": findings, "actions": actions},
        "answer": "\n".join([summary, *findings, *actions]),
        "steps": steps,
        "citations": citations,
        "followups": [],
    }
