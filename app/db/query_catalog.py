"""Named analytical SQL catalog backed by whitelisted `.sql` files and read-only SQLite.

Every dashboard chart and Agent BI tool executes an explicit, version-controlled
`.sql` query from `app/sql/` through `get_ro_connection` with parameterized bindings
(never string interpolation) and returns the exact SQL source + EXPLAIN QUERY PLAN
for interview transparency.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.db.connection import get_ro_connection


@dataclass(frozen=True)
class QuerySpec:
    query_id: str
    filename: str
    title: str
    category: str
    techniques: tuple[str, ...]
    description: str


# Strict whitelist of named analytical SQL queries (prevents any path traversal).
QUERY_SPECS: tuple[QuerySpec, ...] = (
    QuerySpec(
        query_id="kpi_overview",
        filename="kpi_overview.sql",
        title="核心制造 KPI 总览（加权 OEE / FPY / MTBF / MTTR 及环比）",
        category="KPI总览",
        techniques=("Multi-table JOIN", "CTE", "Conditional Aggregation", "Weighted OEE Rollup"),
        description="按分子分母先汇总再做比率的方式计算当期与上期加权 OEE/A/P/Q、FPY、MTBF 与 MTTR。",
    ),
    QuerySpec(
        query_id="oee_daily_trend",
        filename="oee_daily_trend.sql",
        title="每日 OEE 趋势与 7 日滚动均线 / 环比波动",
        category="趋势分析",
        techniques=("CTE", "Window AVG (7d Moving Avg)", "Calendar RANGE (1d / 7d)"),
        description="按日计算加权 OEE，并叠加 7 日滚动均值以及日环比/周环比百分点波动。",
    ),
    QuerySpec(
        query_id="line_ranking",
        filename="line_ranking.sql",
        title="产线绩效排行与厂内均值对比",
        category="产线对标",
        techniques=("4-table JOIN", "DENSE_RANK()", "RANK() OVER PARTITION", "AVG() OVER PARTITION", "Day/Night Conditional Agg"),
        description="展示全部产线加权 OEE、目标差距、厂内均线偏差、全局与厂内排名以及白夜班断层。",
    ),
    QuerySpec(
        query_id="downtime_pareto",
        filename="downtime_pareto.sql",
        title="停机故障原因 80/20 帕累托分析",
        category="停机分析",
        techniques=("4-table JOIN", "CTE", "ROW_NUMBER()", "Cumulative Window SUM() OVER"),
        description="按停机总分钟降序计算占比与累计占比，同时关联每类停机原因的首要贡献设备。",
    ),
    QuerySpec(
        query_id="shift_defect_heatmap",
        filename="shift_defect_heatmap.sql",
        title="产线 × 班次 OEE 与不良率矩阵热力图",
        category="班次矩阵",
        techniques=("Multi-table JOIN", "Window Share SUM() OVER PARTITION", "ROW_NUMBER() Top Defect"),
        description="按产线与白/夜班交叉展示 OEE、不良率、班均停机与 Top 1 缺陷类型。",
    ),
    QuerySpec(
        query_id="anomaly_detection",
        filename="anomaly_detection.sql",
        title="产线异常波动检测（基线骤降 / 班次断层 / 高 MTTR 预警）",
        category="异常预警",
        techniques=("Multi-CTE", "Baseline vs Recent Conditional Agg", "Severity Classification", "Window RANK()"),
        description="将近 N 天表现与历史基线对比，自动识别 OEE 骤降、白夜班断层及高 MTTR 停机预警。",
    ),
    QuerySpec(
        query_id="quality_defects_breakdown",
        filename="quality_defects_breakdown.sql",
        title="质检缺陷拆解与报废成本累计占比",
        category="质量分析",
        techniques=("Multi-table JOIN", "CTE", "Cumulative Window SUM() OVER", "Top Equipment Attribution"),
        description="汇总各缺陷代码的数量、报废成本、影响班次及首要关联设备，计算帕累托累计占比。",
    ),
    QuerySpec("equipment_reliability", "equipment_reliability.sql", "设备维修与停机时长排名",
              "设备可靠性", ("JOIN", "FILTER", "RANK()"), "分开统计设备故障修复与全部非计划停机。"),
    QuerySpec(
        query_id="drilldown_events",
        filename="drilldown_events.sql",
        title="停机故障工单下钻明细（支持全维度交叉筛选）",
        category="下钻明细",
        techniques=("5-table JOIN", "Parameterized Cross-Filters", "Ordered Pagination"),
        description="支持按日期、工厂、产线、班次、产品与停机原因交叉筛选工单级停机事件。",
    ),
)

_SPEC_BY_ID: dict[str, QuerySpec] = {spec.query_id: spec for spec in QUERY_SPECS}


def _clean_optional_str(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip()
    return s if s else None


def _parse_iso_date(raw: str | None, fallback: str) -> date:
    return date.fromisoformat(_clean_optional_str(raw) or fallback)


class QueryCatalog:
    """Registry and read-only runner for versioned analytical `.sql` templates."""

    def __init__(self, db_path: Path, sql_dir: Path) -> None:
        self.db_path = Path(db_path)
        self.sql_dir = Path(sql_dir)
        self._sql_cache: dict[str, str] = {}
        self._load_all_sql()

    def _load_all_sql(self) -> None:
        for spec in QUERY_SPECS:
            sql_file = (self.sql_dir / spec.filename).resolve()
            if not sql_file.is_file():
                raise FileNotFoundError(f"Required analytical SQL file missing: {sql_file}")
            self._sql_cache[spec.query_id] = sql_file.read_text(encoding="utf-8").strip()

    def list_queries(self) -> list[dict[str, Any]]:
        """Return metadata and full SQL source for every named query."""
        return [
            {
                "query_id": spec.query_id,
                "title": spec.title,
                "category": spec.category,
                "description": spec.description,
                "techniques": list(spec.techniques),
                "sql": self._sql_cache[spec.query_id],
            }
            for spec in QUERY_SPECS
        ]

    def get_sql(self, query_id: str) -> dict[str, Any]:
        """Return metadata and full SQL source by whitelisted query_id."""
        spec = _SPEC_BY_ID.get(query_id)
        if spec is None:
            raise KeyError(f"Unknown analytical query_id: {query_id}")
        return {
            "query_id": spec.query_id,
            "title": spec.title,
            "category": spec.category,
            "description": spec.description,
            "techniques": list(spec.techniques),
            "sql": self._sql_cache[spec.query_id],
        }

    def get_date_bounds(self) -> tuple[str, str]:
        """Fetch the min and max `run_date` present in the database."""
        with get_ro_connection(self.db_path) as conn:
            row = conn.execute(
                "SELECT MIN(run_date) AS min_d, MAX(run_date) AS max_d FROM fact_production_runs"
            ).fetchone()
        min_d = str(row["min_d"] or "2026-09-29")
        max_d = str(row["max_d"] or "2026-12-27")
        return min_d, max_d

    def equipment_line(self, equipment_id: str) -> str:
        with get_ro_connection(self.db_path) as db:
            row = db.execute("SELECT line_id FROM dim_equipment WHERE equipment_id=?", (equipment_id,)).fetchone()
        if not row:
            raise ValueError("未知设备，请核对设备编号。")
        return row[0]

    def get_filter_options(self) -> dict[str, Any]:
        """Return all dimension values & preset date ranges for Power BI slicers."""
        min_d_str, max_d_str = self.get_date_bounds()
        max_d = date.fromisoformat(max_d_str)
        min_d = date.fromisoformat(min_d_str)

        with get_ro_connection(self.db_path) as conn:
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
                    "FROM dim_line ORDER BY line_id"
                ).fetchall()
            ]
            products = [
                dict(r)
                for r in conn.execute(
                    "SELECT product_id, product_name, product_family, unit_std_cost, ideal_cycle_sec "
                    "FROM dim_product ORDER BY product_id"
                ).fetchall()
            ]

        presets = [
            {
                "id": "14d",
                "label": "近 14 天",
                "days": 14,
                "date_start": max(min_d, max_d - timedelta(days=13)).isoformat(),
                "date_end": max_d_str,
            },
            {
                "id": "30d",
                "label": "近 30 天",
                "days": 30,
                "date_start": max(min_d, max_d - timedelta(days=29)).isoformat(),
                "date_end": max_d_str,
            },
            {
                "id": "90d",
                "label": "全 90 天",
                "days": (max_d - min_d).days + 1,
                "date_start": min_d_str,
                "date_end": max_d_str,
            },
        ]

        return {
            "date_min": min_d_str,
            "date_max": max_d_str,
            "default_date_start": presets[1]["date_start"],  # Default 30d window
            "default_date_end": max_d_str,
            "presets": presets,
            "factories": factories,
            "lines": lines,
            "products": products,
            "shifts": [
                {"shift_code": "DAY", "label": "白班 (DAY)"},
                {"shift_code": "NIGHT", "label": "夜班 (NIGHT)"},
            ],
        }

    def _normalize_params(self, query_id: str, params: dict[str, Any] | None) -> dict[str, Any]:
        """Build complete, type-safe SQLite named parameters for the requested query."""
        raw = dict(params or {})
        min_d_str, max_d_str = self.get_date_bounds()

        # Anchor defaults to the requested end, never to a later snapshot date.
        end_d = _parse_iso_date(raw.get("date_end"), max_d_str)
        default_start = max(date.fromisoformat(min_d_str), end_d - timedelta(days=29))
        start_d = _parse_iso_date(raw.get("date_start"), default_start.isoformat())
        if start_d > end_d:
            raise ValueError("开始日期不能晚于结束日期")

        base: dict[str, Any] = {
            "date_start": start_d.isoformat(),
            "date_end": end_d.isoformat(),
            "factory_id": _clean_optional_str(raw.get("factory_id")),
            "line_id": _clean_optional_str(raw.get("line_id")),
            "shift_code": _clean_optional_str(raw.get("shift_code")),
            "product_id": _clean_optional_str(raw.get("product_id")),
        }
        if base["shift_code"]:
            base["shift_code"] = base["shift_code"].upper()

        if query_id == "equipment_reliability":
            base["equipment_id"] = _clean_optional_str(raw.get("equipment_id"))
            return base

        if query_id == "kpi_overview":
            # Compute equal-length immediately preceding comparison period if not explicitly given.
            span_days = max(1, (end_d - start_d).days + 1)
            prev_end_default = start_d - timedelta(days=1)
            prev_start_default = prev_end_default - timedelta(days=span_days - 1)
            prev_start = _parse_iso_date(raw.get("prev_start"), prev_start_default.isoformat())
            prev_end = _parse_iso_date(raw.get("prev_end"), prev_end_default.isoformat())
            base["prev_start"] = prev_start.isoformat()
            base["prev_end"] = prev_end.isoformat()
            return base

        if query_id == "downtime_pareto":
            inc = raw.get("include_planned", False)
            if isinstance(inc, str):
                inc_int = 1 if inc.strip().lower() in ("1", "true", "yes") else 0
            else:
                inc_int = 1 if bool(inc) else 0
            base["include_planned"] = inc_int
            return base

        if query_id == "anomaly_detection":
            days = int(raw.get("recent_days", 14))
            if not 1 <= days <= 90:
                raise ValueError("分析周期必须为 1 至 90 天")
            fallback = max(date.fromisoformat(min_d_str), end_d - timedelta(days=days-1))
            start = _parse_iso_date(raw.get("recent_start") or raw.get("date_start"), fallback.isoformat())
            if start > end_d:
                raise ValueError("预警起始日期不能晚于结束日期")
            return {**base, "date_start": start.isoformat(), "recent_start": start.isoformat()}

        if query_id == "drilldown_events":
            base["event_id"] = _clean_optional_str(raw.get("event_id"))
            base["reason_code"] = _clean_optional_str(raw.get("reason_code"))
            try:
                limit = int(raw.get("limit", 100))
            except (TypeError, ValueError):
                limit = 100
            base["limit"] = max(1, min(limit, 5000))
            return base

        return base

    def run_named_query(
        self,
        query_id: str,
        params: dict[str, Any] | None = None,
        include_explain: bool = True,
    ) -> dict[str, Any]:
        """Execute a whitelisted `.sql` query via strict read-only SQLite connection."""
        spec = _SPEC_BY_ID.get(query_id)
        if spec is None:
            raise KeyError(f"Unknown analytical query_id: {query_id}")

        sql = self._sql_cache[query_id]
        bound_params = self._normalize_params(query_id, params)

        t0 = time.perf_counter()
        with get_ro_connection(self.db_path) as conn:
            explain_plan: list[dict[str, Any]] = []
            if include_explain:
                plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {sql}", bound_params).fetchall()
                explain_plan = [
                    {
                        "id": int(r["id"]),
                        "parent": int(r["parent"]),
                        "detail": str(r["detail"]),
                    }
                    for r in plan_rows
                ]
            rows = [dict(r) for r in conn.execute(sql, bound_params).fetchall()]
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        return {
            "query_id": spec.query_id,
            "title": spec.title,
            "techniques": list(spec.techniques),
            "sql": sql,
            "params": bound_params,
            "rows": rows,
            "row_count": len(rows),
            "latency_ms": round(elapsed_ms, 2),
            "explain_plan": explain_plan,
        }
