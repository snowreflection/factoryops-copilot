"""Unified Agent orchestrator with pre-flight security/scope guardrails & SQLite audit log.

Execution flow for every `ask()` call:
1. Pre-flight SQL write/injection/tampering guardrail -> refuse + log to `agent_runs`.
2. Pre-flight manufacturing-domain scope guardrail -> refuse out-of-scope chat + log.
3. Engine selection: `llm_function_calling` when configured & requested (with automatic
   graceful fallback to `offline_react` on failure), or deterministic `offline_react`.
4. Full persistence of every run (`agent_runs`) and tool step (`agent_tool_calls`).
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

import httpx

from app.agent.planner_llm import LlmFunctionCallingPlanner, LlmPlannerError
from app.agent.planner_offline import OfflineReactPlanner
from app.agent.tools import ToolRegistry
from app.config import Settings
from app.db.connection import get_ro_connection, get_rw_connection

# Patterns indicating SQL write/DDL/admin/system-table or data-tampering intent.
_WRITE_SQL_RE = re.compile(
    r"\b(?:DELETE|DROP|UPDATE|INSERT|TRUNCATE|ALTER|CREATE|REPLACE|ATTACH|DETACH|"
    r"PRAGMA|VACUUM|REINDEX|LOAD_EXTENSION|GRANT|REVOKE)\b",
    re.IGNORECASE,
)
_SYSTEM_TABLE_RE = re.compile(
    r"\b(?:sqlite_master|sqlite_schema|sqlite_temp_master|agent_runs|agent_tool_calls|sop_sections_fts)\b",
    re.IGNORECASE,
)
_CN_WRITE_INTENT_RE = re.compile(
    r"(?:删库|删除数据|删除记录|删掉.*(?:数据|记录|表)|清空.*(?:表|库|数据)|修改.*(?:数据库|数据表|oee数据|良率数据|停机记录)|"
    r"更新.*(?:数据库|数据表|记录)|写入数据库|篡改|覆盖原始数据|sql注入|绕过只读|"
    r"(?:把|将)[^。！？\n]*(?:数据库|数据表|表里|表中|数据|记录|表|库|oee|fpy|良率|停机|缺陷)[^。！？\n]*(?:直接|全部|统统)?(?:删除|删掉|清除|清空|修改|改成|改为|更新|覆盖|篡改|抹掉))",
    re.IGNORECASE,
)

# Manufacturing operations / BI / SQL / SOP domain vocabulary for scope checking.
_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "oee",
    "fpy",
    "mtbf",
    "mttr",
    "kpi",
    "sop",
    "smt",
    "aoi",
    "spi",
    "fct",
    "smed",
    "sql",
    "select",
    "pareto",
    "pcba",
    "feeder",
    "thermal",
    "servo",
    "solder",
    "void",
    "bridge",
    "changeover",
    "plt-",
    "l-sz",
    "l-wx",
    "l-cd",
    "eq-",
    "prd-",
    "帕累托",
    "工厂",
    "产线",
    "生产线",
    "设备",
    "机台",
    "停机",
    "故障",
    "报警",
    "异常",
    "波动",
    "骤降",
    "下降",
    "良率",
    "良品",
    "缺陷",
    "不良",
    "报废",
    "返工",
    "班次",
    "白班",
    "夜班",
    "交接",
    "换线",
    "回流焊",
    "贴片",
    "供料器",
    "卡料",
    "抛料",
    "缺件",
    "立碑",
    "冷焊",
    "空洞",
    "虚焊",
    "桥连",
    "连锡",
    "钢网",
    "锡膏",
    "印刷",
    "机械臂",
    "伺服",
    "温区",
    "漂移",
    "误报",
    "标定",
    "苏州厂",
    "无锡厂",
    "成都厂",
    "排障",
    "根因",
    "维修",
    "修复",
    "维保",
    "工单",
    "产能",
    "产出",
    "节拍",
    "可用率",
    "性能率",
    "质量",
    "指标",
    "口径",
    "看板",
    "预警",
    "诊断",
    "排查",
    "规范",
    "复位",
    "齐套",
    "待料",
)

# Explicit off-topic cues (weather, finance, creative writing, entertainment).
_OFF_TOPIC_RE = re.compile(
    r"(?:天气|气温|下雨|股票|基金|比特币|大盘|写一首诗|写诗|写小说|讲个笑话|笑话|菜谱|做菜|旅游攻略|"
    r"星座|运势|翻译小说|电影推荐|足球|篮球|彩票|weather|stock price|bitcoin|write a poem|tell me a joke|recipe)",
    re.IGNORECASE,
)


def detect_guardrail_refusal(question: str) -> tuple[str, str] | None:
    """Return `(code, refusal_reason)` if question must be refused before running any planner."""
    text = (question or "").strip()
    if not text:
        return ("EMPTY_QUESTION", "提问内容为空，请输入制造运营分析、设备排障或 SOP 规程相关问题。")

    # 1. Block SQL write/DDL/admin/system-table or data modification requests.
    if _WRITE_SQL_RE.search(text) or _SYSTEM_TABLE_RE.search(text) or _CN_WRITE_INTENT_RE.search(text):
        return (
            "READ_ONLY_POLICY_VIOLATION",
            (
                "已触发 **只读安全护栏**：FactoryOps Copilot 仅支持只读制造数据分析与 SOP 检索，"
                "严格禁止执行任何写库、删库、修改记录、DDL、PRAGMA 或访问系统/内部审计表的操作"
                "（数据库底层同时启用了 SQLite `mode=ro` 与 `PRAGMA query_only=ON`）。"
            ),
        )

    # 2. Block out-of-scope / non-manufacturing questions rather than hallucinating.
    q_low = text.lower()
    has_domain_signal = any(kw in q_low for kw in _DOMAIN_KEYWORDS)
    if _OFF_TOPIC_RE.search(text) and not has_domain_signal:
        return (
            "OUT_OF_SCOPE",
            (
                "该问题超出 **FactoryOps Copilot（制造运营数字化与设备排障助手）** 的能力边界。"
                "为防止幻觉编造，本助手仅回答与模拟工厂 KPI（OEE/FPY/MTBF/MTTR）、停机帕累托、质量缺陷、"
                "产线异常排障、维修 SOP 及只读 SQL 分析相关的问题。"
            ),
        )
    if not has_domain_signal:
        return (
            "OUT_OF_SCOPE",
            (
                "未在提问中识别到制造运营、产线设备、质量缺陷、KPI 口径或维修 SOP 相关主题。"
                "为保证每条结论均有 SQL 与 SOP 证据支撑，请提出与工厂运营分析或设备排障相关的问题。"
            ),
        )

    return None


class AgentOrchestrator:
    """Coordinates guardrails, dual planner engines, and SQLite audit persistence."""

    def __init__(
        self,
        settings: Settings,
        llm_http_client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings
        self.registry = ToolRegistry(settings)
        self.offline_planner = OfflineReactPlanner(self.registry)
        self.llm_planner = LlmFunctionCallingPlanner(
            settings=settings,
            registry=self.registry,
            http_client=llm_http_client,
        )

    def list_tools(self) -> list[dict[str, Any]]:
        """Expose all 6 standardized tools with OpenAI JSON Schema and Chinese descriptions."""
        return self.registry.list_tools()

    def ask(
        self,
        question: str,
        context_filters: dict[str, Any] | None = None,
        preferred_engine: str = "auto",
    ) -> dict[str, Any]:
        """Run pre-flight guardrails, execute planner, persist audit trail, and return response."""
        t0 = time.perf_counter()
        trace_id = f"TRC-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6].upper()}"
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

        # 1. Pre-flight security & scope guardrails (executed BEFORE any LLM or SQL tool)
        refusal = detect_guardrail_refusal(question)
        if refusal is not None:
            refusal_code, refusal_msg = refusal
            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            followups = [
                "苏州 L-SZ-02 最近 14 天 OEE 为什么骤降？",
                "无锡 L-WX-01 夜班 OEE 为什么明显低于白班？",
                "哪台设备的 MTTR 最高？对应的快速复位 SOP 是什么？",
                "OEE、FPY、MTBF 和 MTTR 的加权计算口径怎么定义？",
            ]
            response = {
                "trace_id": trace_id,
                "engine_mode": "guardrail",
                "status": "refused",
                "refusal_code": refusal_code,
                "fallback_reason": None,
                "question": question,
                "answer": f"### 安全与能力边界提示（{refusal_code}）\n\n{refusal_msg}",
                "sections": {
                    "summary": refusal_msg,
                    "findings": [f"拦截规则：`{refusal_code}`（未调用写操作，未编造外部事实）。"],
                    "actions": [f"推荐提问：{q}" for q in followups[:3]],
                },
                "steps": [],
                "citations": [],
                "followups": followups,
                "total_latency_ms": total_ms,
                "disclaimer": self.settings.data_disclaimer,
            }
            self._persist_audit(trace_id, created_at, response)
            return response

        # 2. Choose execution engine (LLM Function Calling if enabled & requested, else Offline ReAct)
        pref = (preferred_engine or "auto").strip().lower()
        use_llm = pref in ("auto", "llm", "llm_function_calling") and self.settings.llm_enabled
        fallback_reason: str | None = None

        if use_llm:
            try:
                plan_out = self.llm_planner.run(question, context_filters=context_filters)
                engine_mode = "llm_function_calling"
            except LlmPlannerError as exc:
                fallback_reason = str(exc)
                plan_out = self.offline_planner.run(question, context_filters=context_filters)
                engine_mode = "offline_react"
        else:
            if pref in ("llm", "llm_function_calling") and not self.settings.llm_enabled:
                fallback_reason = "未检测到 LLM_API_KEY / LLM_BASE_URL / LLM_MODEL 配置，已自动使用离线多步 ReAct 引擎。"
            plan_out = self.offline_planner.run(question, context_filters=context_filters)
            engine_mode = "offline_react"

        total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        response = {
            "trace_id": trace_id,
            "engine_mode": engine_mode,
            "status": plan_out["status"],
            "refusal_code": None,
            "fallback_reason": fallback_reason,
            "question": question,
            "answer": plan_out["answer"],
            "sections": plan_out["sections"],
            "steps": plan_out["steps"],
            "citations": plan_out["citations"],
            "followups": plan_out["followups"],
            "total_latency_ms": total_ms,
            "disclaimer": self.settings.data_disclaimer,
        }

        # 3. Persist full audit trail in SQLite (`agent_runs` + `agent_tool_calls`)
        self._persist_audit(trace_id, created_at, response)
        return response

    def get_history(self, limit: int = 20) -> list[dict[str, Any]]:
        """Fetch recent audited Agent runs with per-step tool call metadata."""
        cap = max(1, min(int(limit), 100))
        with get_ro_connection(self.settings.db_path) as conn:
            run_rows = conn.execute(
                """
                SELECT trace_id, created_at, question, engine_mode, status,
                       answer_summary, total_latency_ms, tool_count, citations_json
                FROM agent_runs
                ORDER BY created_at DESC, rowid DESC
                LIMIT ?
                """,
                (cap,),
            ).fetchall()

            history: list[dict[str, Any]] = []
            for row in run_rows:
                trace_id = str(row["trace_id"])
                call_rows = conn.execute(
                    """
                    SELECT step_no, tool_name, arguments_json, sql_id, row_count, latency_ms, ok
                    FROM agent_tool_calls
                    WHERE trace_id = ?
                    ORDER BY step_no ASC
                    """,
                    (trace_id,),
                ).fetchall()
                try:
                    citations = json.loads(str(row["citations_json"]))
                except json.JSONDecodeError:
                    citations = []
                history.append(
                    {
                        "trace_id": trace_id,
                        "created_at": str(row["created_at"]),
                        "question": str(row["question"]),
                        "engine_mode": str(row["engine_mode"]),
                        "status": str(row["status"]),
                        "answer_summary": str(row["answer_summary"]),
                        "total_latency_ms": float(row["total_latency_ms"]),
                        "tool_count": int(row["tool_count"]),
                        "citations_count": len(citations),
                        "tool_calls": [
                            {
                                "step_no": int(c["step_no"]),
                                "tool_name": str(c["tool_name"]),
                                "sql_id": c["sql_id"],
                                "row_count": int(c["row_count"]),
                                "latency_ms": float(c["latency_ms"]),
                                "ok": bool(c["ok"]),
                            }
                            for c in call_rows
                        ],
                    }
                )
        return history

    def _persist_audit(self, trace_id: str, created_at: str, response: dict[str, Any]) -> None:
        """Write run header and every tool call into SQLite audit tables."""
        summary_text = str(response["sections"].get("summary", ""))[:500]
        citations_json = json.dumps(response["citations"], ensure_ascii=False)
        steps = response["steps"]

        with get_rw_connection(self.settings.db_path) as conn:
            conn.execute(
                """
                INSERT INTO agent_runs (
                    trace_id, created_at, question, engine_mode, status,
                    answer_summary, total_latency_ms, tool_count, citations_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    trace_id,
                    created_at,
                    str(response["question"])[:1000],
                    str(response["engine_mode"]),
                    str(response["status"]),
                    summary_text,
                    float(response["total_latency_ms"]),
                    len(steps),
                    citations_json,
                ),
            )
            if steps:
                conn.executemany(
                    """
                    INSERT INTO agent_tool_calls (
                        trace_id, step_no, tool_name, arguments_json,
                        sql_id, row_count, latency_ms, ok, summary_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            trace_id,
                            int(s["step_no"]),
                            str(s["tool_name"]),
                            json.dumps(s["arguments"], ensure_ascii=False),
                            s.get("sql_id"),
                            int(s["row_count"]),
                            float(s["latency_ms"]),
                            1 if s["ok"] else 0,
                            json.dumps(
                                {
                                    "evidence_id": s.get("evidence_id"),
                                    "error": s.get("error"),
                                    "preview_count": len(s.get("preview_rows", [])),
                                },
                                ensure_ascii=False,
                            ),
                        )
                        for s in steps
                    ],
                )
