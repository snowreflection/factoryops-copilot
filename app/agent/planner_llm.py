"""Optional OpenAI-compatible Function Calling planner (`llm_function_calling`).

Activated ONLY when LLM_API_KEY + LLM_BASE_URL + LLM_MODEL are configured in `.env`.
Executes up to 5 rounds of tool_calls against the EXACT SAME `ToolRegistry` used by
the offline planner, assigns `[SQL#N]` and `[SOP#N]` evidence IDs, and raises
`LlmPlannerError` on network/API/timeout errors so `AgentOrchestrator` can fall back
cleanly to `offline_react`.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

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
    "4. Answer concisely in Chinese with three clear sections: 结论摘要, 关键数据依据, 根因与处置建议."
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
        context_filters: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.settings.llm_enabled:
            raise LlmPlannerError("LLM 未配置完整（缺少 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL）。")

        endpoint = self.settings.llm_base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Authorization": f"Bearer {self.settings.llm_api_key}",
            "Content-Type": "application/json",
        }

        user_prompt = question
        if context_filters:
            non_empty = {k: v for k, v in context_filters.items() if v not in (None, "")}
            if non_empty:
                user_prompt = f"{question}\n\n[当前看板筛选上下文]: {json.dumps(non_empty, ensure_ascii=False)}"

        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ]

        steps: list[dict[str, Any]] = []
        citations: list[dict[str, Any]] = []
        sql_counter = 0
        sop_counter = 0
        tools_payload = self.registry.openai_tools_schema()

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
                    except json.JSONDecodeError:
                        parsed_args = {}

                    res = self.registry.execute(tool_name, parsed_args)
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
                                }
                            )

                    steps.append(
                        {
                            "step_no": len(steps) + 1,
                            "thought": str(message.get("content") or f"LLM 第 {round_idx} 轮决定调用 `{tool_name}`"),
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

            first_line = next((ln.strip("# ").strip() for ln in final_text.splitlines() if ln.strip()), final_text[:160])
            return {
                "status": "completed",
                "sections": {
                    "summary": first_line,
                    "findings": [c["detail"] if c["kind"] == "sql" else c["title"] for c in citations if c["kind"] == "sql"],
                    "actions": [c["snippet"] for c in citations if c["kind"] == "sop"],
                },
                "answer": final_text,
                "steps": steps,
                "citations": citations,
                "followups": [
                    "检查全厂近 14 天异常预警产线",
                    "对比无锡 L-WX-01 白夜班 OEE 断层",
                    "查看近 30 天非计划停机 80/20 帕累托分析",
                ],
            }
        finally:
            if owns_client:
                client.close()
