"""FastAPI application entrypoint with strict CSP, security headers, and rate limiting.

# TODO(security): Local single-user portfolio demonstration scope.
# This application binds strictly to 127.0.0.1 and serves 100% synthetic simulated data
# (seed=20261228). Multi-tenant OAuth2/OIDC authentication, plant-level RBAC, and TLS/HTTPS
# termination are intentionally omitted for zero-setup offline demos. Before any shared or
# production deployment:
#   1. Place behind a TLS-terminating reverse proxy (Nginx / Envoy / Azure Front Door).
#   2. Enforce enterprise SSO (OIDC/SAML) + plant/line-scoped RBAC authorization middleware.
#   3. Replace the in-memory sliding-window rate limiter with a distributed Redis limiter.
#   4. Route audit logs (`agent_runs`, `agent_tool_calls`, `X-Request-ID`) to central SIEM.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections import deque
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware

from app.agent.orchestrator import AgentOrchestrator
from app.api import agent_router, bi_router, sql_router
from app.config import Settings, load_settings
from app.db.connection import get_ro_connection
from app.db.query_catalog import QueryCatalog
from app.db.seed_data import SIMULATION_SEED, ensure_database_ready
from app.db.sql_guard import SafeSqlRunner

logger = logging.getLogger("factoryops.web")

# Strict offline CSP: zero 'unsafe-inline', zero 'unsafe-eval', zero external CDNs.
STRICT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

SAFE_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class SlidingWindowRateLimiter:
    """Thread-safe in-memory per-IP sliding-window rate limiter (default 600 req/min).

    Keeps a monotonic timestamp deque per client IP and evicts entries older than
    `window_seconds`. Protects local analytical and Agent endpoints from accidental
    request storms without requiring external infrastructure.
    """

    def __init__(self, max_requests: int = 600, window_seconds: float = 60.0) -> None:
        self.max_requests = max(1, int(max_requests))
        self.window_seconds = float(window_seconds)
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, client_key: str) -> tuple[bool, int]:
        """Return `(allowed, retry_after_seconds)` for the given client IP key."""
        now = time.monotonic()
        cutoff = now - self.window_seconds

        with self._lock:
            # Periodic cleanup if many distinct keys accumulate.
            if len(self._hits) > 1024:
                stale = [k for k, dq in self._hits.items() if not dq or dq[-1] < cutoff]
                for k in stale:
                    del self._hits[k]

            bucket = self._hits.setdefault(client_key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= self.max_requests:
                retry_after = max(1, int(self.window_seconds - (now - bucket[0])) + 1)
                return False, retry_after

            bucket.append(now)
            return True, 0


class SecurityHeadersAndRateLimitMiddleware(BaseHTTPMiddleware):
    """Attach X-Request-ID, enforce API rate limit, and inject strict HTTP security headers."""

    async def dispatch(self, request: Request, call_next: Any) -> Any:
        incoming_id = request.headers.get("X-Request-ID", "").strip()
        request_id = incoming_id if SAFE_REQUEST_ID_RE.match(incoming_id) else uuid.uuid4().hex[:16]
        request.state.request_id = request_id

        # Ensure DB is initialized even if TestClient invokes routes without lifespan context.
        if not getattr(request.app.state, "db_ready", False):
            ensure_database_ready(
                request.app.state.settings.db_path,
                request.app.state.settings.sop_dir,
            )
            request.app.state.db_ready = True

        path = request.url.path
        if path.startswith("/api/"):
            client_ip = request.client.host if request.client else "127.0.0.1"
            allowed, retry_after = request.app.state.rate_limiter.allow(client_ip)
            if not allowed:
                response = JSONResponse(
                    status_code=429,
                    content={
                        "error": {
                            "code": "RATE_LIMITED",
                            "message": "请求频率超过限流阈值，请稍后再试。",
                            "request_id": request_id,
                        }
                    },
                    headers={"Retry-After": str(retry_after)},
                )
                self._apply_security_headers(response, path, request_id)
                return response

        response = await call_next(request)
        self._apply_security_headers(response, path, request_id)
        return response

    @staticmethod
    def _apply_security_headers(response: Any, path: str, request_id: str) -> None:
        response.headers["Content-Security-Policy"] = STRICT_CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        response.headers["X-Request-ID"] = request_id
        if path.startswith("/api/") or path == "/health":
            response.headers["Cache-Control"] = "no-store"


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create a configured FastAPI application instance (supports isolated test settings)."""
    resolved_settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ensure_database_ready(resolved_settings.db_path, resolved_settings.sop_dir)
        app.state.db_ready = True
        yield

    app = FastAPI(
        title="FactoryOps Copilot",
        version="1.0.0",
        description="Offline manufacturing SQL analytics, Power BI dashboard, and multi-tool Agent copilot (simulated data).",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )

    # Wire immutable settings and single-responsibility domain services onto app.state.
    app.state.settings = resolved_settings
    app.state.db_ready = False
    app.state.rate_limiter = SlidingWindowRateLimiter(max_requests=resolved_settings.rate_limit_rpm)
    app.state.catalog = QueryCatalog(resolved_settings.db_path, resolved_settings.sql_dir)
    app.state.sql_runner = SafeSqlRunner(
        resolved_settings.db_path,
        max_rows=resolved_settings.sql_max_rows,
        progress_steps=resolved_settings.sql_timeout_steps,
    )
    app.state.orchestrator = AgentOrchestrator(resolved_settings)

    app.add_middleware(SecurityHeadersAndRateLimitMiddleware)

    # Register API routers (no wildcard CORS; same-origin loopback design).
    app.include_router(bi_router)
    app.include_router(sql_router)
    app.include_router(agent_router)

    # Mount zero-dependency offline static frontend.
    if resolved_settings.static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(resolved_settings.static_dir)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(resolved_settings.static_dir / "index.html")

    @app.get("/health", tags=["Health"])
    def health_check(request: Request) -> dict[str, Any]:
        """Return service health, synthetic dataset bounds, row counts, and LLM status."""
        s = request.app.state.settings
        with get_ro_connection(s.db_path) as conn:
            date_row = conn.execute(
                "SELECT MIN(run_date) AS min_d, MAX(run_date) AS max_d, COUNT(*) AS runs FROM fact_production_runs"
            ).fetchone()
            factories = conn.execute("SELECT COUNT(*) FROM dim_factory").fetchone()[0]
            lines = conn.execute("SELECT COUNT(*) FROM dim_line").fetchone()[0]
            equipment = conn.execute("SELECT COUNT(*) FROM dim_equipment").fetchone()[0]
            products = conn.execute("SELECT COUNT(*) FROM dim_product").fetchone()[0]
            downtime_events = conn.execute("SELECT COUNT(*) FROM fact_downtime_events").fetchone()[0]
            quality_defects = conn.execute("SELECT COUNT(*) FROM fact_quality_defects").fetchone()[0]
            sop_sections = conn.execute("SELECT COUNT(*) FROM sop_sections").fetchone()[0]

        return {
            "status": "ok",
            "app": "FactoryOps Copilot",
            "version": "1.0.0",
            "is_simulated": True,
            "seed": SIMULATION_SEED,
            "disclaimer": s.data_disclaimer,
            "llm_enabled": s.llm_enabled,
            "default_engine": "llm_function_calling" if s.llm_enabled else "offline_react",
            "database": {
                "date_start": date_row["min_d"] if date_row else None,
                "date_end": date_row["max_d"] if date_row else None,
                "factories": factories,
                "lines": lines,
                "equipment": equipment,
                "products": products,
                "production_runs": date_row["runs"] if date_row else 0,
                "downtime_events": downtime_events,
                "quality_defects": quality_defects,
                "sop_sections": sop_sections,
            },
        }

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        first_err = exc.errors()[0] if exc.errors() else {}
        field_loc = ".".join(str(p) for p in first_err.get("loc", []))
        msg = first_err.get("msg", "请求参数校验失败。")
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "VALIDATION_ERROR",
                    "message": f"参数校验失败（{field_loc}）：{msg}" if field_loc else msg,
                    "request_id": getattr(request.state, "request_id", None),
                }
            },
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        request_id = getattr(request.state, "request_id", None)
        logger.exception("Unhandled error for request_id=%s path=%s", request_id, request.url.path)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "服务内部处理失败，请检查请求参数或查看本地服务日志。",
                    "request_id": request_id,
                }
            },
        )

    return app


app = create_app()
