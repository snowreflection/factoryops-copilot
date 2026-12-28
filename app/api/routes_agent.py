"""Multi-tool operational Agent Copilot endpoints (ask, tools, audit history, SOP catalog)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Query, Request

from app.api.schemas import AgentAskRequest
from app.db.connection import get_ro_connection
from app.kb.sop_index import list_sops

router = APIRouter(prefix="/api/agent", tags=["Agent Copilot"])


@router.post("/ask")
def ask_agent(request: Request, payload: AgentAskRequest) -> dict[str, Any]:
    """Run the dual-engine multi-tool operational Agent with guardrails and audit logging."""
    engine = "offline_react" if payload.preferred_engine == "offline" else payload.preferred_engine
    return request.app.state.orchestrator.ask(
        question=payload.question,
        context_filters=payload.context_filters,
        preferred_engine=engine,
    )


@router.get("/tools")
def get_agent_tools(request: Request) -> dict[str, Any]:
    """Return the OpenAI-compatible JSON Schemas and descriptions of all 6 Agent tools."""
    settings = request.app.state.settings
    tools = request.app.state.orchestrator.list_tools()
    return {
        "tools": tools,
        "count": len(tools),
        "llm_enabled": settings.llm_enabled,
        "default_engine": "llm_function_calling" if settings.llm_enabled else "offline_react",
    }


@router.get("/history")
def get_agent_history(
    request: Request,
    limit: int = Query(default=20, ge=1, le=100),
) -> dict[str, Any]:
    """Return recent audited Agent runs together with invoked tool summaries."""
    db_path = request.app.state.settings.db_path
    with get_ro_connection(db_path) as conn:
        run_rows = conn.execute(
            """
            SELECT
                trace_id,
                created_at,
                question,
                engine_mode,
                status,
                answer_summary,
                total_latency_ms,
                tool_count,
                citations_json
            FROM agent_runs
            ORDER BY created_at DESC, rowid DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

        trace_ids = [r["trace_id"] for r in run_rows]
        calls_by_trace: dict[str, list[dict[str, Any]]] = {}
        if trace_ids:
            placeholders = ",".join("?" for _ in trace_ids)
            call_rows = conn.execute(
                f"""
                SELECT
                    trace_id,
                    step_no,
                    tool_name,
                    sql_id,
                    row_count,
                    latency_ms,
                    ok
                FROM agent_tool_calls
                WHERE trace_id IN ({placeholders})
                ORDER BY trace_id, step_no ASC
                """,
                trace_ids,
            ).fetchall()
            for c in call_rows:
                calls_by_trace.setdefault(c["trace_id"], []).append(
                    {
                        "step_no": c["step_no"],
                        "tool_name": c["tool_name"],
                        "sql_id": c["sql_id"],
                        "row_count": c["row_count"],
                        "latency_ms": c["latency_ms"],
                        "ok": bool(c["ok"]),
                    }
                )

    runs: list[dict[str, Any]] = []
    for r in run_rows:
        try:
            citations = json.loads(r["citations_json"]) if r["citations_json"] else []
        except json.JSONDecodeError:
            citations = []
        steps = calls_by_trace.get(r["trace_id"], [])
        runs.append(
            {
                "trace_id": r["trace_id"],
                "created_at": r["created_at"],
                "question": r["question"],
                "engine_mode": r["engine_mode"],
                "status": r["status"],
                "answer_summary": r["answer_summary"],
                "total_latency_ms": r["total_latency_ms"],
                "tool_count": r["tool_count"],
                "citations": citations,
                "citations_count": len(citations),
                "tools_used": [s["tool_name"] for s in steps],
                "steps": steps,
                "tool_calls": steps,
            }
        )

    return {"runs": runs, "count": len(runs)}


@router.get("/sops")
def get_sop_catalog(request: Request) -> dict[str, Any]:
    """Return all indexed simulated SOP documents and section outlines."""
    sops = list_sops(request.app.state.settings.db_path)
    return {"sops": sops, "count": len(sops)}
