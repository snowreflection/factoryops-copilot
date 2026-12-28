"""Read-only SQL sandbox endpoints protected by multi-layer `SafeSqlRunner` guardrails."""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Request, HTTPException
from fastapi.responses import JSONResponse

from app.api.schemas import SqlExecuteRequest
from app.db.sql_guard import SqlGuardError

router = APIRouter(prefix="/api/sql", tags=["Read-Only SQL Sandbox"])


def _sanitize_sqlite_error(exc: Exception) -> tuple[str, str]:
    """Map low-level SQLite errors to clean user messages without leaking file paths."""
    raw = str(exc)
    lower = raw.lower()
    if "interrupted" in lower:
        return (
            "SQL_TIMEOUT",
            "查询超出单次 SQLite VM 指令步数上限，已被安全中断。请增加筛选条件或缩小聚合范围。",
        )
    if "readonly" in lower or "attempt to write" in lower:
        return (
            "SQL_READONLY_VIOLATION",
            "数据库连接处于只读模式（mode=ro / query_only=ON），拒绝一切写操作。",
        )
    # Strip any path-like substrings if SQLite happens to mention a filename.
    cleaned = raw.split("\n")[0][:240]
    return ("SQL_EXECUTION_ERROR", f"SQL 执行错误：{cleaned}")


@router.get("/schema")
def get_sql_schema(request: Request) -> dict[str, Any]:
    """Return whitelisted tables/views, columns, sample row counts, and preset example queries."""
    return request.app.state.sql_runner.get_schema_overview()


@router.post("/execute")
def execute_sandbox_sql(request: Request, payload: SqlExecuteRequest) -> Any:
    """Validate and execute a read-only SQL query inside the sandboxed SQLite runner."""
    runner = request.app.state.sql_runner
    try:
        return runner.execute_readonly(payload.sql, include_explain=payload.include_explain)
    except SqlGuardError as exc:
        code = getattr(exc, "code", "SQL_GUARD_BLOCKED")
        message = getattr(exc, "message", str(exc))
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error_code": code,
                "message": message,
                "detail": message,
                "request_id": getattr(request.state, "request_id", None),
            },
        )
    except sqlite3.Error as exc:
        code, message = _sanitize_sqlite_error(exc)
        return JSONResponse(
            status_code=400,
            content={
                "ok": False,
                "error_code": code,
                "message": message,
                "detail": message,
                "request_id": getattr(request.state, "request_id", None),
            },
        )


@router.post("/named/{query_id}")
def execute_named(request: Request, query_id: str, filters: dict[str, str | int | bool | None]):
    """Replay only server-owned SQL. Edited SQL always goes through /execute."""
    allowed = {
        "date_start",
        "date_end",
        "factory_id",
        "line_id",
        "shift_code",
        "product_id",
        "reason_code",
        "include_planned",
        "limit",
    }
    if query_id == "equipment_reliability":
        allowed.add("equipment_id")
    if set(filters) - allowed:
        raise HTTPException(422, "命名查询仅接受看板筛选条件。")
    if query_id == "drilldown_events":
        filters["limit"] = 100
    try:
        result = request.app.state.catalog.run_named_query(query_id, filters)
    except KeyError as exc:
        raise HTTPException(404, "未知查询") from exc
    except (ValueError, TypeError, OverflowError) as exc:
        raise HTTPException(422, "筛选参数无效") from exc
    rows = result["rows"]
    return {**result, "ok": True, "columns": list(rows[0]) if rows else [], "truncated": False}
