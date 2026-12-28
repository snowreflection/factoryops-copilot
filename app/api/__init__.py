"""FastAPI router package for FactoryOps Copilot."""

from __future__ import annotations

from app.api.routes_agent import router as agent_router
from app.api.routes_bi import router as bi_router
from app.api.routes_sql import router as sql_router

__all__ = ["bi_router", "sql_router", "agent_router"]
