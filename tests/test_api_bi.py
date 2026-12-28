"""REST API, BI slicers, CSV export + formula-injection neutralization,
HTTP security headers, error sanitization, and rate-limiting tests (PLAN.md §6).
"""

from __future__ import annotations

import csv
import io
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, Settings
from tests.conftest import SIM_DATE_END, SIM_DATE_START, build_test_app


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    """Support standard API envelope (`rows` / `items` / `data`) or raw list."""
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("rows", "items", "data", "events", "anomalies", "defects", "lines", "trend", "pareto", "heatmap"):
            if isinstance(payload.get(key), list):
                return payload[key]
    raise AssertionError(f"Could not find list payload in response: {payload!r}")


# ---------------------------------------------------------------------------
# 1. Health & Filters
# ---------------------------------------------------------------------------


def test_health_endpoint_returns_metadata_and_disclaimer(api_client: TestClient) -> None:
    resp = api_client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert str(body.get("status", "")).lower() in ("ok", "healthy")
    serialized = str(body)
    assert "2026-09-29" in serialized and "2026-12-27" in serialized
    assert "模拟" in serialized or "simulated" in serialized.lower()
    assert "llm_enabled" in body


def test_bi_filters_endpoint(api_client: TestClient) -> None:
    resp = api_client.get("/api/bi/filters")
    assert resp.status_code == 200
    body = resp.json()
    assert len(body["factories"]) == 3
    assert len(body["lines"]) == 9
    assert len(body["products"]) == 6
    assert len(body["shifts"]) >= 2
    serialized = str(body)
    assert SIM_DATE_START in serialized and SIM_DATE_END in serialized


# ---------------------------------------------------------------------------
# 2. BI Analytical Endpoints & Slicer Combinations
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"date_start": "2026-12-14", "date_end": SIM_DATE_END},
        {"date_start": "2026-11-28", "date_end": SIM_DATE_END, "factory_id": "PLT-SZ"},
        {"date_start": "2026-12-14", "date_end": SIM_DATE_END, "line_id": "L-SZ-02"},
        {"date_start": "2026-12-07", "date_end": SIM_DATE_END, "line_id": "L-WX-01", "shift_code": "NIGHT"},
        {"date_start": SIM_DATE_START, "date_end": SIM_DATE_END, "product_id": "PRD-AUTO-ECU"},
    ],
)
def test_bi_overview_slicer_combos_and_oee_conservation(
    api_client: TestClient, params: dict[str, str]
) -> None:
    resp = api_client.get("/api/bi/overview", params=params)
    assert resp.status_code == 200
    body = resp.json()

    # Support either {"current": {...}, "previous": {...}} or {"rows": [...]}
    cur = body.get("current")
    if cur is None and isinstance(body.get("rows"), list) and body["rows"]:
        cur = body["rows"][0]
    assert isinstance(cur, dict), f"Unexpected overview payload: {body}"

    a = float(cur["availability"])
    p = float(cur["performance"])
    q = float(cur["quality_oee"])
    oee = float(cur["oee"])
    assert abs((a * p * q) - oee) < 1e-10


def test_bi_trend_lines_pareto_heatmap_anomalies_defects_drilldown(api_client: TestClient) -> None:
    base = {"date_start": "2026-12-14", "date_end": SIM_DATE_END}

    # /api/bi/trend
    r_trend = api_client.get("/api/bi/trend", params=base)
    assert r_trend.status_code == 200
    trend_rows = _extract_rows(r_trend.json())
    assert len(trend_rows) == 14
    assert "oee_ma7" in trend_rows[-1]

    # /api/bi/lines
    r_lines = api_client.get("/api/bi/lines", params=base)
    assert r_lines.status_code == 200
    line_rows = _extract_rows(r_lines.json())
    assert len(line_rows) == 9
    assert any(r["line_id"] == "L-SZ-02" for r in line_rows)

    # /api/bi/pareto (unplanned vs include_planned=true)
    r_pareto_unp = api_client.get("/api/bi/pareto", params={**base, "include_planned": "false"})
    assert r_pareto_unp.status_code == 200
    pareto_unp = _extract_rows(r_pareto_unp.json())
    assert len(pareto_unp) >= 4
    assert all(r["reason_code"] != "CHANGEOVER" for r in pareto_unp)

    r_pareto_all = api_client.get("/api/bi/pareto", params={**base, "include_planned": "true"})
    assert r_pareto_all.status_code == 200
    pareto_all = _extract_rows(r_pareto_all.json())
    assert any(r["reason_code"] == "CHANGEOVER" for r in pareto_all)

    # /api/bi/heatmap
    r_heat = api_client.get("/api/bi/heatmap", params=base)
    assert r_heat.status_code == 200
    heat_rows = _extract_rows(r_heat.json())
    assert len(heat_rows) == 18

    # /api/bi/anomalies
    r_anom = api_client.get("/api/bi/anomalies", params={"recent_days": 14})
    assert r_anom.status_code == 200
    anom_rows = _extract_rows(r_anom.json())
    sz02 = next(r for r in anom_rows if r["line_id"] == "L-SZ-02")
    assert sz02["severity"] == "CRITICAL"

    # /api/bi/defects
    r_def = api_client.get("/api/bi/defects", params={**base, "line_id": "L-SZ-02"})
    assert r_def.status_code == 200
    def_rows = _extract_rows(r_def.json())
    assert len(def_rows) >= 2
    assert def_rows[0]["defect_code"] in ("SOLDER_VOID", "COLD_SOLDER")

    # /api/bi/drilldown with cross-filter reason_code
    r_drill = api_client.get(
        "/api/bi/drilldown",
        params={**base, "line_id": "L-SZ-02", "reason_code": "THERMAL_DRIFT", "limit": 20},
    )
    assert r_drill.status_code == 200
    drill_rows = _extract_rows(r_drill.json())
    assert 0 < len(drill_rows) <= 20
    assert all(r["reason_code"] == "THERMAL_DRIFT" and r["line_id"] == "L-SZ-02" for r in drill_rows)


# ---------------------------------------------------------------------------
# 3. CSV Export & Formula-Injection Neutralization
# ---------------------------------------------------------------------------


def test_bi_csv_export_headers_and_content(api_client: TestClient) -> None:
    resp = api_client.get(
        "/api/bi/export.csv",
        params={
            "date_start": "2026-12-14",
            "date_end": SIM_DATE_END,
            "line_id": "L-SZ-02",
            "reason_code": "THERMAL_DRIFT",
        },
    )
    assert resp.status_code == 200
    assert "text/csv" in resp.headers.get("content-type", "").lower()
    cd = resp.headers.get("content-disposition", "")
    assert "attachment" in cd.lower() and ".csv" in cd.lower()

    text = resp.text.lstrip("\ufeff")
    reader = list(csv.DictReader(io.StringIO(text)))
    assert len(reader) > 0
    assert all(row.get("line_id") == "L-SZ-02" for row in reader)
    assert all(row.get("reason_code") == "THERMAL_DRIFT" for row in reader)


@pytest.mark.security
def test_csv_formula_injection_neutralization() -> None:
    """Verify the backend's CSV cell sanitizer neutralizes =, +, -, @, tab, CR prefixes."""
    import app.api.routes_bi as routes_bi
    import app.main as main_mod

    sanitizer = None
    for mod in (routes_bi, main_mod):
        for name in (
            "sanitize_csv_cell",
            "_sanitize_csv_cell",
            "neutralize_csv_value",
            "_neutralize_csv_value",
            "escape_csv_cell",
            "_escape_csv_cell",
            "safe_csv_cell",
            "_safe_csv_cell",
        ):
            fn = getattr(mod, name, None)
            if callable(fn):
                sanitizer = fn
                break
        if sanitizer:
            break

    assert sanitizer is not None, (
        "Expected a testable CSV formula-injection sanitizer helper in app/api/routes_bi.py or app/main.py"
    )
    for dangerous in ("=SUM(A1:A2)", "+cmd|' /C calc'!A0", "-2+3", "@SUM(1+1)", "\t=1+1", "\r=1+1"):
        cleaned = str(sanitizer(dangerous))
        assert cleaned.startswith("'"), f"Formula payload {dangerous!r} was not prefixed with quote: {cleaned!r}"

    # Normal text & plain negative numbers or normal IDs remain usable; plain strings unchanged
    assert str(sanitizer("L-SZ-02")) == "L-SZ-02"
    assert str(sanitizer("THERMAL_DRIFT")) == "THERMAL_DRIFT"


# ---------------------------------------------------------------------------
# 4. SQL Catalog & Read-Only SQL Sandbox Endpoints
# ---------------------------------------------------------------------------


def test_sql_catalog_and_sandbox_endpoints(api_client: TestClient) -> None:
    r_cat = api_client.get("/api/bi/sql-catalog")
    assert r_cat.status_code == 200
    queries = _extract_rows(r_cat.json()) if not isinstance(r_cat.json(), dict) or "queries" not in r_cat.json() else r_cat.json()["queries"]
    assert len(queries) == 9

    r_one = api_client.get("/api/bi/sql-catalog/kpi_overview")
    assert r_one.status_code == 200
    assert "WITH filtered_runs" in r_one.json()["sql"]

    r_bad = api_client.get("/api/bi/sql-catalog/nonexistent_id")
    assert r_bad.status_code in (400, 404)

    r_schema = api_client.get("/api/sql/schema")
    assert r_schema.status_code == 200
    schema_str = str(r_schema.json())
    assert "dim_factory" in schema_str and "agent_runs" not in schema_str

    r_exec_ok = api_client.post(
        "/api/sql/execute",
        json={"sql": "SELECT factory_id, factory_name FROM dim_factory ORDER BY factory_id"},
    )
    assert r_exec_ok.status_code == 200
    exec_body = r_exec_ok.json()
    assert exec_body["ok"] is True
    assert exec_body["row_count"] == 3
    assert len(exec_body["explain_plan"]) > 0

    # Malicious SQL blocked cleanly without leaking Python traceback or filesystem path
    r_exec_bad = api_client.post(
        "/api/sql/execute",
        json={"sql": "DELETE FROM fact_downtime_events;"},
    )
    assert r_exec_bad.status_code in (400, 403, 422)
    err_text = r_exec_bad.text
    assert "Traceback" not in err_text
    assert "D:\\Projects" not in err_text


# ---------------------------------------------------------------------------
# 5. Agent API Endpoints
# ---------------------------------------------------------------------------


def test_agent_api_endpoints_end_to_end(api_client: TestClient) -> None:
    r_tools = api_client.get("/api/agent/tools")
    assert r_tools.status_code == 200
    tools_payload = r_tools.json()
    tools = tools_payload["tools"] if isinstance(tools_payload, dict) and "tools" in tools_payload else _extract_rows(tools_payload)
    assert len(tools) == 8

    r_sops = api_client.get("/api/agent/sops")
    assert r_sops.status_code == 200
    sops_payload = r_sops.json()
    sops = sops_payload["sops"] if isinstance(sops_payload, dict) and "sops" in sops_payload else _extract_rows(sops_payload)
    assert len(sops) == 8

    r_ask = api_client.post(
        "/api/agent/ask",
        json={
            "question": "苏州 SMT-2号线 (L-SZ-02) 近14天 OEE 为什么下降？",
            "context_filters": {"line_id": "L-SZ-02", "date_start": "2026-12-14", "date_end": SIM_DATE_END},
        },
    )
    assert r_ask.status_code == 200
    ask_body = r_ask.json()
    assert ask_body["status"] == "completed"
    assert len(ask_body["steps"]) >= 3
    assert "[SQL#" in ask_body["answer"] and "[SOP#" in ask_body["answer"]
    trace_id = ask_body["trace_id"]

    r_hist = api_client.get("/api/agent/history")
    assert r_hist.status_code == 200
    hist_payload = r_hist.json()
    runs = hist_payload["runs"] if isinstance(hist_payload, dict) and "runs" in hist_payload else _extract_rows(hist_payload)
    assert any(run["trace_id"] == trace_id for run in runs)


# ---------------------------------------------------------------------------
# 6. HTTP Security Headers & Rate Limiting (PLAN.md §6.2 & A3)
# ---------------------------------------------------------------------------


@pytest.mark.security
@pytest.mark.parametrize("path", ["/", "/health", "/api/bi/filters", "/api/bi/overview"])
def test_http_security_headers_and_strict_csp(api_client: TestClient, path: str) -> None:
    resp = api_client.get(path)
    assert resp.status_code == 200
    headers = {k.lower(): v for k, v in resp.headers.items()}

    csp = headers.get("content-security-policy", "")
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "object-src 'none'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp.lower(), f"CSP must NOT allow unsafe-inline: {csp}"
    assert "unsafe-eval" not in csp.lower(), f"CSP must NOT allow unsafe-eval: {csp}"

    assert headers.get("x-content-type-options", "").lower() == "nosniff"
    assert headers.get("x-frame-options", "").upper() == "DENY"
    perm = headers.get("permissions-policy", "").lower()
    assert "camera=()" in perm and "microphone=()" in perm and "geolocation=()" in perm
    assert headers.get("x-request-id"), "Missing X-Request-ID header"

    # Wildcard CORS must NOT be enabled
    assert headers.get("access-control-allow-origin") != "*"

    # /api/* responses must set Cache-Control: no-store
    if path.startswith("/api/"):
        assert "no-store" in headers.get("cache-control", "").lower()


@pytest.mark.security
def test_rate_limiter_enforces_429_when_exceeded(seeded_db_path: Path) -> None:
    tight_settings = Settings(
        project_root=PROJECT_ROOT,
        db_path=seeded_db_path,
        sql_dir=PROJECT_ROOT / "app" / "sql",
        sop_dir=PROJECT_ROOT / "app" / "kb" / "docs",
        static_dir=PROJECT_ROOT / "app" / "static",
        host="127.0.0.1",
        port=8010,
        llm_base_url="",
        llm_model="",
        llm_api_key="",
        llm_timeout_seconds=10.0,
        rate_limit_rpm=5,
    )
    app = build_test_app(tight_settings)
    with TestClient(app) as client:
        statuses = [client.get("/api/bi/filters").status_code for _ in range(8)]
    assert statuses[0] == 200
    assert 429 in statuses, f"Expected HTTP 429 after exceeding rate_limit_rpm=5, got {statuses}"
