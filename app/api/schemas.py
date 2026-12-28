"""Pydantic request and response schemas for FactoryOps Copilot REST APIs.

All schemas enforce strict input validation (bounds, formats, allowed enums) so
malformed parameters are rejected cleanly at the API boundary before hitting SQLite.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ErrorDetail(BaseModel):
    """Standardized error payload that never exposes tracebacks or local paths."""

    code: str
    message: str
    request_id: str | None = None


class SqlExecuteRequest(BaseModel):
    """Payload for POST /api/sql/execute read-only SQL sandbox."""

    model_config = ConfigDict(extra="forbid")

    sql: str = Field(..., min_length=1, max_length=12_000, description="Read-only SELECT/WITH SQL statement.")
    include_explain: bool = Field(default=True, description="Include SQLite EXPLAIN QUERY PLAN output.")

    @field_validator("sql")
    @classmethod
    def _strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("SQL 语句不能为空。")
        return cleaned


class AgentAskRequest(BaseModel):
    """Payload for POST /api/agent/ask multi-tool operational copilot."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(..., min_length=1, max_length=2_000, description="Natural-language manufacturing question.")
    context_filters: dict[str, Any] | None = Field(
        default=None,
        description="Optional active Power BI slicer context (date_start, date_end, factory_id, line_id, shift_code, product_id).",
    )
    preferred_engine: Literal["auto", "offline_react", "offline", "llm_function_calling"] = Field(
        default="auto",
        description="Execution engine selector; defaults to offline deterministic ReAct when no LLM key is configured.",
    )

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("提问内容不能为空。")
        return cleaned

    @field_validator("context_filters")
    @classmethod
    def _sanitize_context_filters(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        allowed_keys = {
            "date_start",
            "date_end",
            "factory_id",
            "line_id",
            "shift_code",
            "product_id",
            "reason_code",
            "recent_days",
        }
        cleaned: dict[str, Any] = {}
        for key, raw in value.items():
            if key not in allowed_keys:
                continue
            if raw is None:
                continue
            if isinstance(raw, str):
                trimmed = raw.strip()
                if trimmed:
                    cleaned[key] = trimmed
            else:
                cleaned[key] = raw
        return cleaned or None
