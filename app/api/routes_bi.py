"""Power BI analytical REST endpoints backed by parameterized named SQL files.

Every analytical query executes strictly through `QueryCatalog` / `get_ro_connection`
(`?mode=ro` + `PRAGMA query_only = ON`) with validated date windows and optional
cross-filter parameters (`factory_id`, `line_id`, `shift_code`, `product_id`, `reason_code`).
"""

from __future__ import annotations

import csv
import io
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.db.connection import get_ro_connection

router = APIRouter(prefix="/api/bi", tags=["Power BI Analytics"])

# Characters that spreadsheet software (Excel / LibreOffice Calc) may interpret as formulas.
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
VALID_SHIFTS = {"DAY", "NIGHT"}


def sanitize_csv_cell(value: Any) -> str:
    """Neutralize CSV/DDE formula injection per OWASP CSV injection defense guidance.

    Numeric types (`int` / `float`) are serialized directly so Excel keeps numeric formatting.
    String values beginning with `=`, `+`, `-`, `@`, TAB, or CR (even after leading spaces)
    are prefixed with a single quote `'` so they are treated strictly as literal text.
    """
    if value is None:
        return ""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    text = str(value)
    stripped = text.lstrip(" ")
    if text.startswith(FORMULA_PREFIXES) or stripped.startswith(FORMULA_PREFIXES):
        return "'" + text
    return text


def _clean_optional_str(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _clean_shift(shift_code: str | None) -> str | None:
    cleaned = _clean_optional_str(shift_code)
    if cleaned is None:
        return None
    upper = cleaned.upper()
    if upper not in VALID_SHIFTS:
        raise HTTPException(status_code=422, detail="shift_code 必须为 DAY 或 NIGHT。")
    return upper


def _get_db_date_bounds(request: Request) -> tuple[date, date]:
    """Read actual min/max production dates from SQLite via read-only connection."""
    db_path = request.app.state.settings.db_path
    with get_ro_connection(db_path) as conn:
        row = conn.execute(
            "SELECT MIN(run_date) AS min_d, MAX(run_date) AS max_d FROM fact_production_runs"
        ).fetchone()
    if row and row["min_d"] and row["max_d"]:
        return date.fromisoformat(row["min_d"]), date.fromisoformat(row["max_d"])
    return date(2026, 9, 29), date(2026, 12, 27)


def _resolve_date_window(
    request: Request,
    date_start: str | None,
    date_end: str | None,
    default_days: int = 30,
) -> tuple[date, date]:
    """Validate and resolve the active [date_start, date_end] window.

    Defaults to the latest 30 days of data so period-over-period KPI deltas always
    have a full preceding 30-day baseline while capturing all planted anomalies.
    """
    min_d, max_d = _get_db_date_bounds(request)

    try:
        end_d = date.fromisoformat(date_end.strip()) if _clean_optional_str(date_end) else max_d
        if _clean_optional_str(date_start):
            start_d = date.fromisoformat(date_start.strip())
        else:
            start_d = max(min_d, end_d - timedelta(days=default_days - 1))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="日期格式必须为 YYYY-MM-DD。") from exc

    if start_d > end_d:
        raise HTTPException(status_code=422, detail="开始日期 date_start 不能晚于结束日期 date_end。")
    return start_d, end_d


def _build_common_params(
    request: Request,
    date_start: str | None,
    date_end: str | None,
    factory_id: str | None,
    line_id: str | None,
    shift_code: str | None,
    product_id: str | None,
) -> tuple[dict[str, Any], date, date]:
    start_d, end_d = _resolve_date_window(request, date_start, date_end)
    params: dict[str, Any] = {
        "date_start": start_d.isoformat(),
        "date_end": end_d.isoformat(),
        "factory_id": _clean_optional_str(factory_id),
        "line_id": _clean_optional_str(line_id),
        "shift_code": _clean_shift(shift_code),
        "product_id": _clean_optional_str(product_id),
    }
    return params, start_d, end_d


def _compute_kpi_deltas(current: dict[str, Any] | None, previous: dict[str, Any] | None) -> dict[str, float | None]:
    """Compute human-friendly period-over-period deltas (pp for rates, % or min for volumes)."""
    if not current or not previous:
        return {
            "oee_pp": None,
            "availability_pp": None,
            "performance_pp": None,
            "quality_fpy_pp": None,
            "unplanned_downtime_pct": None,
            "mttr_delta_min": None,
            "mtbf_delta_min": None,
            "scrap_cost_pct": None,
        }

    def _pp(key: str) -> float | None:
        cur_v, prev_v = current.get(key), previous.get(key)
        if cur_v is None or prev_v is None:
            return None
        return round((float(cur_v) - float(prev_v)) * 100.0, 2)

    def _pct(key: str) -> float | None:
        cur_v, prev_v = current.get(key), previous.get(key)
        if cur_v is None or prev_v is None or float(prev_v) == 0:
            return None
        return round(((float(cur_v) - float(prev_v)) / float(prev_v)) * 100.0, 1)

    def _diff(key: str) -> float | None:
        cur_v, prev_v = current.get(key), previous.get(key)
        if cur_v is None or prev_v is None:
            return None
        return round(float(cur_v) - float(prev_v), 1)

    return {
        "oee_pp": _pp("oee"),
        "availability_pp": _pp("availability"),
        "performance_pp": _pp("performance"),
        "quality_fpy_pp": _pp("quality_fpy"),
        "unplanned_downtime_pct": _pct("unplanned_downtime_min"),
        "mttr_delta_min": _diff("mttr_min"),
        "mtbf_delta_min": _diff("mtbf_min"),
        "scrap_cost_pct": _pct("total_scrap_cost"),
    }


def _resolve_target_oee(
    request: Request,
    factory_id: str | None,
    line_id: str | None,
) -> float:
    """Resolve the active OEE benchmark line for the trend chart based on active slicers."""
    db_path = request.app.state.settings.db_path
    with get_ro_connection(db_path) as conn:
        if line_id:
            row = conn.execute("SELECT target_oee FROM dim_line WHERE line_id = ?", (line_id,)).fetchone()
            if row:
                return float(row["target_oee"])
        if factory_id:
            row = conn.execute("SELECT target_oee FROM dim_factory WHERE factory_id = ?", (factory_id,)).fetchone()
            if row:
                return float(row["target_oee"])
        row = conn.execute("SELECT ROUND(AVG(target_oee), 4) AS avg_t FROM dim_line").fetchone()
        if row and row["avg_t"]:
            return float(row["avg_t"])
    return 0.84


@router.get("/filters")
def get_filters(request: Request) -> dict[str, Any]:
    """Return all slicer options (factories, lines, products, shifts, date presets)."""
    settings = request.app.state.settings
    min_d, max_d = _get_db_date_bounds(request)

    with get_ro_connection(settings.db_path) as conn:
        factories = [
            dict(r)
            for r in conn.execute(
                "SELECT factory_id, factory_name, city, region, plant_type, target_oee, is_simulated "
                "FROM dim_factory ORDER BY factory_id"
            ).fetchall()
        ]
        lines = [
            dict(r)
            for r in conn.execute(
                "SELECT line_id, factory_id, line_name, process_type, design_cycle_sec, target_oee, target_fpy "
                "FROM dim_line ORDER BY factory_id, line_id"
            ).fetchall()
        ]
        products = [
            dict(r)
            for r in conn.execute(
                "SELECT product_id, product_name, product_family, unit_std_cost, ideal_cycle_sec "
                "FROM dim_product ORDER BY product_id"
            ).fetchall()
        ]
        reasons = [
            dict(r)
            for r in conn.execute(
                "SELECT DISTINCT reason_code, reason_label, downtime_category, is_planned "
                "FROM fact_downtime_events ORDER BY is_planned ASC, reason_code ASC"
            ).fetchall()
        ]

    presets = [
        {
            "id": "14d",
            "label": "近 14 天",
            "days": 14,
            "date_start": max(min_d, max_d - timedelta(days=13)).isoformat(),
            "date_end": max_d.isoformat(),
        },
        {
            "id": "30d",
            "label": "近 30 天",
            "days": 30,
            "date_start": max(min_d, max_d - timedelta(days=29)).isoformat(),
            "date_end": max_d.isoformat(),
        },
        {
            "id": "90d",
            "label": "全量 90 天",
            "days": (max_d - min_d).days + 1,
            "date_start": min_d.isoformat(),
            "date_end": max_d.isoformat(),
        },
    ]

    return {
        "date_range": {"min_date": min_d.isoformat(), "max_date": max_d.isoformat()},
        "presets": presets,
        "default_preset": "30d",
        "factories": factories,
        "lines": lines,
        "products": products,
        "shifts": [
            {"shift_code": "DAY", "label": "白班 (DAY)"},
            {"shift_code": "NIGHT", "label": "夜班 (NIGHT)"},
        ],
        "reasons": reasons,
        "is_simulated": True,
        "disclaimer": settings.data_disclaimer,
    }


@router.get("/overview")
def get_kpi_overview(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Execute weighted KPI rollup (OEE = A * P * Q, FPY, MTBF, MTTR) with period-over-period deltas."""
    params, start_d, end_d = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    span_days = (end_d - start_d).days + 1
    prev_end = start_d - timedelta(days=1)
    prev_start = prev_end - timedelta(days=span_days - 1)

    query_params = {
        **params,
        "prev_start": prev_start.isoformat(),
        "prev_end": prev_end.isoformat(),
    }
    catalog = request.app.state.catalog
    result = catalog.run_named_query("kpi_overview", query_params)

    current = next((r for r in result["rows"] if r.get("period_bucket") == "CURRENT"), None)
    previous = next((r for r in result["rows"] if r.get("period_bucket") == "PREVIOUS"), None)
    deltas = _compute_kpi_deltas(current, previous)

    # Use consistent 14-day anomaly window (matching /api/bi/anomalies & Agent default)
    # unless the user selected a narrower custom span (<14 days).
    recent_days = min(max(span_days, 7), 14)
    recent_start = (end_d - timedelta(days=recent_days - 1)).isoformat()
    anom_res = catalog.run_named_query(
        "anomaly_detection",
        {
            "recent_start": recent_start,
            "date_end": end_d.isoformat(),
            "factory_id": params["factory_id"],
            "line_id": params["line_id"],
        },
    )
    critical_count = sum(1 for r in anom_res["rows"] if r.get("severity") == "CRITICAL")
    warning_count = sum(1 for r in anom_res["rows"] if r.get("severity") == "WARNING")

    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": params,
        "period": {
            "date_start": start_d.isoformat(),
            "date_end": end_d.isoformat(),
            "prev_start": prev_start.isoformat(),
            "prev_end": prev_end.isoformat(),
            "span_days": span_days,
        },
        "current": current,
        "previous": previous,
        "deltas": deltas,
        "alerts": {
            "total": critical_count + warning_count,
            "critical": critical_count,
            "warning": warning_count,
            "recent_days": recent_days,
        },
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
        "explain_plan": result.get("explain_plan", []),
    }


@router.get("/trend")
def get_oee_trend(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Execute daily OEE trend with 7-day rolling moving average and DoD/WoW LAG() deltas."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    result = request.app.state.catalog.run_named_query("oee_daily_trend", params)
    target_oee = _resolve_target_oee(request, params["factory_id"], params["line_id"])
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": params,
        "target_oee": target_oee,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/lines")
def get_line_ranking(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Execute line performance ranking with DENSE_RANK(), factory-partitioned AVG(), and shift split."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    result = request.app.state.catalog.run_named_query("line_ranking", params)
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": params,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/pareto")
def get_downtime_pareto(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
    include_planned: bool = Query(default=False),
) -> dict[str, Any]:
    """Execute 80/20 downtime Pareto analysis using cumulative window SUM() OVER."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    query_params = {**params, "include_planned": 1 if include_planned else 0}
    result = request.app.state.catalog.run_named_query("downtime_pareto", query_params)
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": {**params, "include_planned": include_planned},
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/heatmap")
def get_shift_heatmap(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Execute Line x Shift OEE and defect-rate matrix heatmap."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    result = request.app.state.catalog.run_named_query("shift_defect_heatmap", params)
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": params,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/anomalies")
def get_anomalies(
    request: Request,
    recent_days: int = Query(default=14, ge=3, le=60),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Detect line anomalies by comparing recent N days against historical baseline."""
    _, max_d = _get_db_date_bounds(request)
    try:
        end_d = date.fromisoformat(date_end.strip()) if _clean_optional_str(date_end) else max_d
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="日期格式必须为 YYYY-MM-DD。") from exc

    recent_start = (end_d - timedelta(days=recent_days - 1)).isoformat()
    query_params = {
        "recent_start": recent_start,
        "date_end": end_d.isoformat(),
        "factory_id": _clean_optional_str(factory_id),
        "line_id": _clean_optional_str(line_id),
    }
    result = request.app.state.catalog.run_named_query("anomaly_detection", query_params)
    alert_count = sum(1 for r in result["rows"] if r.get("severity") in ("CRITICAL", "WARNING"))
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "recent_days": recent_days,
        "recent_start": recent_start,
        "date_end": end_d.isoformat(),
        "filters": query_params,
        "alert_count": alert_count,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/defects")
def get_quality_defects(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
) -> dict[str, Any]:
    """Execute quality defects breakdown with scrap cost and cumulative share."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    result = request.app.state.catalog.run_named_query("quality_defects_breakdown", params)
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": params,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/drilldown")
def get_drilldown_events(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    """Execute 5-table drill-through downtime event list supporting Pareto cross-filtering."""
    params, _, _ = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    query_params = {
        **params,
        "reason_code": _clean_optional_str(reason_code),
        "limit": limit,
    }
    result = request.app.state.catalog.run_named_query("drilldown_events", query_params)
    return {
        "query_id": result["query_id"],
        "title": result["title"],
        "filters": query_params,
        "rows": result["rows"],
        "row_count": result["row_count"],
        "latency_ms": result["latency_ms"],
    }


@router.get("/export.csv")
def export_drilldown_csv(
    request: Request,
    date_start: str | None = Query(default=None),
    date_end: str | None = Query(default=None),
    factory_id: str | None = Query(default=None),
    line_id: str | None = Query(default=None),
    shift_code: str | None = Query(default=None),
    product_id: str | None = Query(default=None),
    reason_code: str | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
) -> Response:
    """Export filtered downtime events to UTF-8 CSV with formula-injection neutralization."""
    params, start_d, end_d = _build_common_params(
        request, date_start, date_end, factory_id, line_id, shift_code, product_id
    )
    query_params = {
        **params,
        "reason_code": _clean_optional_str(reason_code),
        "limit": limit,
    }
    result = request.app.state.catalog.run_named_query("drilldown_events", query_params)
    rows: list[dict[str, Any]] = result["rows"]

    columns = [
        "event_id",
        "event_date",
        "shift_code",
        "factory_id",
        "factory_name",
        "line_id",
        "line_name",
        "equipment_id",
        "equipment_name",
        "vendor",
        "product_id",
        "product_name",
        "downtime_category",
        "reason_code",
        "reason_label",
        "is_planned",
        "duration_minutes",
        "work_order_no",
    ]

    buf = io.StringIO()
    # Emit UTF-8 BOM so Windows Excel detects Chinese labels automatically.
    buf.write("\ufeff")
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow([sanitize_csv_cell(row.get(col)) for col in columns])

    filename = f"factoryops_downtime_{start_d.isoformat()}_{end_d.isoformat()}.csv"
    return Response(
        content=buf.getvalue().encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/sql-catalog")
def list_sql_catalog(request: Request) -> dict[str, Any]:
    """Return metadata and SQL source for all named BI analytical queries."""
    queries = request.app.state.catalog.list_queries()
    return {"queries": queries, "count": len(queries)}


@router.get("/sql-catalog/{query_id}")
def get_sql_catalog_item(request: Request, query_id: str) -> dict[str, Any]:
    """Return full SQL source and technique tags for a single whitelisted query ID."""
    try:
        return request.app.state.catalog.get_sql(query_id)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise HTTPException(status_code=404, detail=f"未找到命名查询：{query_id}") from exc
