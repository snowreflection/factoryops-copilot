"""Data integrity, weighted OEE mathematical conservation, SQL window functions,
planted anomaly detection, QueryCatalog contract, and EXPLAIN QUERY PLAN tests.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from app.db.connection import get_ro_connection
from app.db.seed_data import (
    FACTORIES,
    LINES,
    PRODUCTS,
    SIM_DAYS,
    SIM_START_DATE,
    generate_seed_database,
)

DATE_START = SIM_START_DATE.isoformat()
DATE_END = (SIM_START_DATE + timedelta(days=SIM_DAYS - 1)).isoformat()

EXPECTED_QUERY_IDS = {
    "equipment_reliability",
    "kpi_overview",
    "oee_daily_trend",
    "line_ranking",
    "downtime_pareto",
    "shift_defect_heatmap",
    "anomaly_detection",
    "quality_defects_breakdown",
    "drilldown_events",
}


def _date_window_params(days: int) -> dict[str, str]:
    end_d = date.fromisoformat(DATE_END)
    start_d = end_d - timedelta(days=days - 1)
    prev_end = start_d - timedelta(days=1)
    prev_start = prev_end - timedelta(days=days - 1)
    return {
        "date_start": start_d.isoformat(),
        "date_end": end_d.isoformat(),
        "prev_start": prev_start.isoformat(),
        "prev_end": prev_end.isoformat(),
    }


# ---------------------------------------------------------------------------
# 1. Star Schema Integrity & Reproducibility
# ---------------------------------------------------------------------------


def test_star_schema_counts_and_simulated_flags(seeded_db_path: Path) -> None:
    with get_ro_connection(seeded_db_path) as conn:
        fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
        assert fk_violations == [], f"Foreign key violations found: {fk_violations}"

        assert conn.execute("SELECT COUNT(*) FROM dim_factory").fetchone()[0] == len(FACTORIES)
        assert conn.execute("SELECT COUNT(*) FROM dim_line").fetchone()[0] == len(LINES)
        assert conn.execute("SELECT COUNT(*) FROM dim_equipment").fetchone()[0] == 27
        assert conn.execute("SELECT COUNT(*) FROM dim_product").fetchone()[0] == len(PRODUCTS)
        assert conn.execute("SELECT COUNT(*) FROM fact_production_runs").fetchone()[0] == 90 * 9 * 2

        non_sim = conn.execute("SELECT COUNT(*) FROM dim_factory WHERE is_simulated != 1").fetchone()[0]
        assert non_sim == 0, "All factories must explicitly carry is_simulated = 1"

        # Robotic servo cell must exist on L-CD-03 for anomaly #3
        servo = conn.execute(
            "SELECT equipment_id, vendor FROM dim_equipment WHERE equipment_id = 'EQ-CD03-RB1'"
        ).fetchone()
        assert servo is not None
        assert "ABB" in servo["vendor"]

        # Date span matches exact 90-day horizon
        min_d, max_d = conn.execute(
            "SELECT MIN(run_date), MAX(run_date) FROM fact_production_runs"
        ).fetchone()
        assert min_d == DATE_START
        assert max_d == DATE_END


def test_fact_table_accounting_invariants(seeded_db_path: Path) -> None:
    with get_ro_connection(seeded_db_path) as conn:
        # operating_minutes + downtime_minutes == planned_minutes
        bad_time = conn.execute(
            """
            SELECT COUNT(*) FROM fact_production_runs
            WHERE ABS((operating_minutes + downtime_minutes) - planned_minutes) > 0.15
            """
        ).fetchone()[0]
        assert bad_time == 0

        # good + scrap + rework == total_units
        bad_units = conn.execute(
            """
            SELECT COUNT(*) FROM fact_production_runs
            WHERE (good_units + scrap_units + rework_units) != total_units
            """
        ).fetchone()[0]
        assert bad_units == 0

        # Defect detail quantities reconcile exactly with run-level defects
        mismatched_defects = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT r.run_id,
                       (r.total_units - r.good_units) AS run_defects,
                       COALESCE(SUM(q.defect_qty), 0) AS detail_defects
                FROM fact_production_runs r
                LEFT JOIN fact_quality_defects q ON r.run_id = q.run_id
                GROUP BY r.run_id
                HAVING run_defects != detail_defects
            )
            """
        ).fetchone()[0]
        assert mismatched_defects == 0

        # Downtime detail duration reconciles with run-level downtime_minutes
        mismatched_dt = conn.execute(
            """
            SELECT COUNT(*) FROM (
                SELECT r.run_id,
                       r.downtime_minutes,
                       COALESCE(SUM(d.duration_minutes), 0) AS detail_dt
                FROM fact_production_runs r
                LEFT JOIN fact_downtime_events d ON r.run_id = d.run_id
                GROUP BY r.run_id
                HAVING ABS(r.downtime_minutes - detail_dt) > 0.25
            )
            """
        ).fetchone()[0]
        assert mismatched_dt == 0

        # Views expose exact fact row counts
        assert (
            conn.execute("SELECT COUNT(*) FROM v_daily_line_oee").fetchone()[0]
            == conn.execute("SELECT COUNT(*) FROM fact_production_runs").fetchone()[0]
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM v_downtime_detail").fetchone()[0]
            == conn.execute("SELECT COUNT(*) FROM fact_downtime_events").fetchone()[0]
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM v_quality_detail").fetchone()[0]
            == conn.execute("SELECT COUNT(*) FROM fact_quality_defects").fetchone()[0]
        )


def test_seed_generation_is_deterministic(tmp_path: Path) -> None:
    db_a = tmp_path / "seed_a.db"
    db_b = tmp_path / "seed_b.db"
    stats_a = generate_seed_database(db_a, reset=True)
    stats_b = generate_seed_database(db_b, reset=True)
    assert stats_a == stats_b

    with get_ro_connection(db_a) as ca, get_ro_connection(db_b) as cb:
        sum_a = ca.execute(
            "SELECT SUM(total_units), SUM(good_units), ROUND(SUM(downtime_minutes), 2) FROM fact_production_runs"
        ).fetchone()
        sum_b = cb.execute(
            "SELECT SUM(total_units), SUM(good_units), ROUND(SUM(downtime_minutes), 2) FROM fact_production_runs"
        ).fetchone()
        assert tuple(sum_a) == tuple(sum_b)


# ---------------------------------------------------------------------------
# 2. Weighted OEE Conservation Across Full & Sliced Aggregations (A2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "label,extra_params",
    [
        ("full_90d", {"days": 90}),
        ("recent_30d", {"days": 30}),
        ("recent_14d", {"days": 14}),
        ("factory_PLT-SZ", {"days": 30, "factory_id": "PLT-SZ"}),
        ("factory_PLT-WX", {"days": 30, "factory_id": "PLT-WX"}),
        ("factory_PLT-CD", {"days": 30, "factory_id": "PLT-CD"}),
        ("line_L-SZ-02_14d", {"days": 14, "line_id": "L-SZ-02"}),
        ("line_L-WX-01_night", {"days": 21, "line_id": "L-WX-01", "shift_code": "NIGHT"}),
        ("line_L-CD-03_30d", {"days": 30, "line_id": "L-CD-03"}),
        ("shift_DAY", {"days": 30, "shift_code": "DAY"}),
        ("shift_NIGHT", {"days": 30, "shift_code": "NIGHT"}),
        ("product_PRD-AUTO-ECU", {"days": 90, "product_id": "PRD-AUTO-ECU"}),
        ("product_PRD-PLC-CPU", {"days": 90, "product_id": "PRD-PLC-CPU"}),
        ("product_PRD-PSU-3K", {"days": 90, "product_id": "PRD-PSU-3K"}),
    ],
)
def test_weighted_oee_conservation_across_slices(
    query_catalog, label: str, extra_params: dict
) -> None:
    days = extra_params["days"]
    win = _date_window_params(days)
    params = {
        **win,
        "factory_id": extra_params.get("factory_id"),
        "line_id": extra_params.get("line_id"),
        "shift_code": extra_params.get("shift_code"),
        "product_id": extra_params.get("product_id"),
    }
    res = query_catalog.run_named_query("kpi_overview", params)
    rows = res["rows"]
    assert len(rows) >= 1, f"No KPI rows returned for slice {label}"
    cur = rows[0]
    assert cur["period_bucket"] == "CURRENT"

    a = cur["availability"]
    p = cur["performance"]
    q = cur["quality_oee"]
    oee = cur["oee"]
    assert 0.0 < a <= 1.0
    assert 0.0 < p <= 1.0
    assert 0.0 < q <= 1.0
    assert 0.0 < oee <= 1.0

    diff = abs((a * p * q) - oee)
    assert diff < 1e-10, (
        f"OEE conservation violated for {label}: A={a}, P={p}, Q={q}, "
        f"A*P*Q={a * p * q:.6f}, OEE={oee:.6f}, diff={diff:.6f}"
    )

    # With one ideal cycle, time-weighted Q must also match the four-decimal piece yield.
    if extra_params.get("product_id"):
        assert abs(q - cur["quality_fpy"]) <= 0.00005 + 1e-12


# ---------------------------------------------------------------------------
# 3. Window Functions Correctness
# ---------------------------------------------------------------------------


def test_oee_daily_trend_window_functions(query_catalog) -> None:
    params = {
        "date_start": DATE_START,
        "date_end": DATE_END,
        "factory_id": None,
        "line_id": None,
        "shift_code": None,
        "product_id": None,
    }
    res = query_catalog.run_named_query("oee_daily_trend", params)
    rows = res["rows"]
    assert len(rows) == SIM_DAYS

    # Check ascending dates, 7-day rolling MA, LAG(1), LAG(7)
    oee_vals = [r["oee"] for r in rows]
    for i, row in enumerate(rows):
        window_slice = oee_vals[max(0, i - 6) : i + 1]
        expected_ma7 = sum(window_slice) / len(window_slice)
        assert abs(row["oee_ma7"] - expected_ma7) < 0.0005, f"MA7 mismatch on idx={i}"

        if i == 0:
            assert row["oee_dod_pp"] is None
        else:
            expected_dod = (oee_vals[i] - oee_vals[i - 1]) * 100.0
            assert abs(row["oee_dod_pp"] - expected_dod) < 0.05

        if i < 7:
            assert row["oee_wow_pp"] is None
        else:
            expected_wow = (oee_vals[i] - oee_vals[i - 7]) * 100.0
            assert abs(row["oee_wow_pp"] - expected_wow) < 0.05


def test_line_ranking_window_and_shift_gap(query_catalog) -> None:
    win = _date_window_params(21)
    params = {
        "date_start": win["date_start"],
        "date_end": win["date_end"],
        "factory_id": None,
        "line_id": None,
        "shift_code": None,
        "product_id": None,
    }
    res = query_catalog.run_named_query("line_ranking", params)
    rows = res["rows"]
    assert len(rows) == 9

    # Verify global DENSE_RANK corresponds to descending OEE
    sorted_desc = sorted(rows, key=lambda r: r["oee"], reverse=True)
    assert sorted_desc[0]["global_rank"] == 1
    assert sorted_desc[-1]["global_rank"] >= 2

    # Verify factory_avg_oee matches partition mean
    by_factory: dict[str, list[dict]] = {}
    for r in rows:
        by_factory.setdefault(r["factory_id"], []).append(r)
    for fid, frows in by_factory.items():
        mean_oee = sum(r["oee"] for r in frows) / len(frows)
        for r in frows:
            assert abs(r["factory_avg_oee"] - mean_oee) < 0.0005
        # Factory ranks should cover 1..3
        assert sorted(r["factory_rank"] for r in frows) == [1, 2, 3]

    # L-WX-01 should exhibit strong positive day_night_gap_pp in last 21d
    wx01 = next(r for r in rows if r["line_id"] == "L-WX-01")
    assert wx01["day_night_gap_pp"] >= 5.0


def test_downtime_pareto_cumulative_window_and_planned_toggle(query_catalog) -> None:
    base_params = {
        "date_start": DATE_START,
        "date_end": DATE_END,
        "factory_id": None,
        "line_id": None,
        "shift_code": None,
        "product_id": None,
    }
    unplanned = query_catalog.run_named_query(
        "downtime_pareto", {**base_params, "include_planned": 0}
    )["rows"]
    assert len(unplanned) >= 5
    assert all(r["is_planned"] == 0 for r in unplanned)
    assert "CHANGEOVER" not in {r["reason_code"] for r in unplanned}

    # Check Pareto cumulative monotonicity and total ~100%
    prev_cum = 0.0
    prev_min = float("inf")
    for idx, r in enumerate(unplanned, start=1):
        assert r["pareto_rank"] == idx
        assert r["total_minutes"] <= prev_min + 1e-6
        assert r["cumulative_pct"] >= prev_cum - 1e-6
        prev_min = r["total_minutes"]
        prev_cum = r["cumulative_pct"]
    assert abs(unplanned[-1]["cumulative_pct"] - 100.0) <= 0.1
    assert abs(sum(r["share_pct"] for r in unplanned) - 100.0) <= 0.2

    with_planned = query_catalog.run_named_query(
        "downtime_pareto", {**base_params, "include_planned": 1}
    )["rows"]
    assert "CHANGEOVER" in {r["reason_code"] for r in with_planned}


def test_shift_defect_heatmap_and_quality_breakdown_and_drilldown(query_catalog) -> None:
    base = {
        "date_start": "2026-12-14",
        "date_end": DATE_END,
        "factory_id": None,
        "line_id": None,
        "shift_code": None,
        "product_id": None,
    }
    heatmap = query_catalog.run_named_query("shift_defect_heatmap", base)["rows"]
    assert len(heatmap) == 18  # 9 lines x 2 shifts
    by_line: dict[str, float] = {}
    for r in heatmap:
        by_line[r["line_id"]] = by_line.get(r["line_id"], 0.0) + r["line_defect_share_pct"]
    for lid, share_sum in by_line.items():
        assert abs(share_sum - 100.0) <= 0.2, f"Line {lid} shift defect share sum={share_sum}"

    defects = query_catalog.run_named_query("quality_defects_breakdown", base)["rows"]
    assert len(defects) == 6
    assert abs(defects[-1]["cumulative_pct"] - 100.0) <= 0.1
    assert all(r["top_equipment_id"] for r in defects)

    drill = query_catalog.run_named_query(
        "drilldown_events",
        {**base, "line_id": "L-SZ-02", "reason_code": "THERMAL_DRIFT", "limit": 15},
    )["rows"]
    assert 0 < len(drill) <= 15
    assert all(r["line_id"] == "L-SZ-02" and r["reason_code"] == "THERMAL_DRIFT" for r in drill)


# ---------------------------------------------------------------------------
# 4. All 3 Planted Operational Anomalies Detected (A2)
# ---------------------------------------------------------------------------


def test_all_three_planted_anomalies_detected(query_catalog) -> None:
    # 14-day window highlights L-SZ-02, L-WX-01, and L-CD-03
    recent_14 = (date.fromisoformat(DATE_END) - timedelta(days=13)).isoformat()
    rows_14 = query_catalog.run_named_query(
        "anomaly_detection",
        {
            "recent_start": recent_14,
            "date_end": DATE_END,
            "factory_id": None,
            "line_id": None,
        },
    )["rows"]
    by_line = {r["line_id"]: r for r in rows_14}

    # Anomaly 1: L-SZ-02 Reflow Oven Thermal Drift (OEE drop > 10pp)
    sz02 = by_line["L-SZ-02"]
    assert sz02["severity"] == "CRITICAL"
    assert sz02["anomaly_type"] == "OEE_SUDDEN_DROP"
    assert sz02["oee_drop_pp"] <= -10.0, f"Expected >10pp drop on L-SZ-02, got {sz02['oee_drop_pp']}"
    assert sz02["top_reason_code"] == "THERMAL_DRIFT"
    assert sz02["top_equipment_id"] == "EQ-SZ02-RF1"

    # Confirm L-SZ-02 defects dominated by SOLDER_VOID / COLD_SOLDER
    sz02_defects = query_catalog.run_named_query(
        "quality_defects_breakdown",
        {
            "date_start": recent_14,
            "date_end": DATE_END,
            "factory_id": None,
            "line_id": "L-SZ-02",
            "shift_code": None,
            "product_id": None,
        },
    )["rows"]
    top2_codes = {r["defect_code"] for r in sz02_defects[:2]}
    assert top2_codes == {"SOLDER_VOID", "COLD_SOLDER"}

    # Anomaly 2: L-WX-01 Night Shift Feeder Jam Gap
    wx01 = by_line["L-WX-01"]
    assert wx01["severity"] in ("CRITICAL", "WARNING")
    assert wx01["shift_gap_pp"] >= 5.0, f"Expected >=5pp night gap on L-WX-01, got {wx01['shift_gap_pp']}"
    assert wx01["top_reason_code"] == "FEEDER_JAM"
    assert wx01["top_equipment_id"] == "EQ-WX01-PN1"

    wx01_night_defects = query_catalog.run_named_query(
        "quality_defects_breakdown",
        {
            "date_start": (date.fromisoformat(DATE_END) - timedelta(days=20)).isoformat(),
            "date_end": DATE_END,
            "factory_id": None,
            "line_id": "L-WX-01",
            "shift_code": "NIGHT",
            "product_id": None,
        },
    )["rows"]
    assert wx01_night_defects[0]["defect_code"] == "MISSING_COMPONENT"

    # Anomaly 3: L-CD-03 High MTTR Robotic Servo Alarm (checked over 30-day window too)
    recent_30 = (date.fromisoformat(DATE_END) - timedelta(days=29)).isoformat()
    rows_30 = query_catalog.run_named_query(
        "anomaly_detection",
        {
            "recent_start": recent_30,
            "date_end": DATE_END,
            "factory_id": None,
            "line_id": None,
        },
    )["rows"]
    cd03_30 = next(r for r in rows_30 if r["line_id"] == "L-CD-03")
    assert cd03_30["severity"] in ("WARNING", "CRITICAL")
    assert cd03_30["recent_mttr_min"] >= 24.0
    assert cd03_30["top_reason_code"] == "SERVO_ALARM"
    assert cd03_30["top_equipment_id"] == "EQ-CD03-RB1"

    # Non-anomalous baseline line should stay NORMAL
    assert by_line["L-SZ-01"]["severity"] == "NORMAL"


# ---------------------------------------------------------------------------
# 5. QueryCatalog Contract & EXPLAIN QUERY PLAN Index Verification
# ---------------------------------------------------------------------------


def test_query_catalog_contract_and_path_traversal_guard(query_catalog) -> None:
    listed = query_catalog.list_queries()
    ids = {item["query_id"] for item in listed}
    assert ids == EXPECTED_QUERY_IDS
    for item in listed:
        assert item["title"]
        assert item["sql"].strip()
        assert item.get("techniques")

    with pytest.raises((KeyError, ValueError)):
        query_catalog.get_sql("../db/schema")
    with pytest.raises((KeyError, ValueError)):
        query_catalog.get_sql("nonexistent_query")


def test_explain_query_plan_uses_indexes(query_catalog) -> None:
    win = _date_window_params(14)
    checks = [
        (
            "kpi_overview",
            {
                **win,
                "factory_id": None,
                "line_id": "L-SZ-02",
                "shift_code": None,
                "product_id": None,
            },
        ),
        (
            "oee_daily_trend",
            {
                "date_start": win["date_start"],
                "date_end": win["date_end"],
                "factory_id": None,
                "line_id": "L-SZ-02",
                "shift_code": None,
                "product_id": None,
            },
        ),
        (
            "downtime_pareto",
            {
                "date_start": win["date_start"],
                "date_end": win["date_end"],
                "factory_id": None,
                "line_id": "L-SZ-02",
                "shift_code": None,
                "product_id": None,
                "include_planned": 0,
            },
        ),
        (
            "quality_defects_breakdown",
            {
                "date_start": win["date_start"],
                "date_end": win["date_end"],
                "factory_id": None,
                "line_id": "L-SZ-02",
                "shift_code": None,
                "product_id": None,
            },
        ),
        (
            "drilldown_events",
            {
                "date_start": win["date_start"],
                "date_end": win["date_end"],
                "factory_id": None,
                "line_id": "L-SZ-02",
                "shift_code": None,
                "product_id": None,
                "reason_code": "THERMAL_DRIFT",
                "limit": 20,
            },
        ),
    ]
    for qid, params in checks:
        res = query_catalog.run_named_query(qid, params)
        plan = res.get("explain_plan") or []
        assert len(plan) > 0, f"Expected non-empty EXPLAIN QUERY PLAN for {qid}"
        plan_text = "\n".join(str(step) for step in plan).upper()
        expected = {"downtime_pareto": "IDX_DOWNTIME_DATE_LINE_REASON",
                    "quality_defects_breakdown": "IDX_DEFECTS_DATE_LINE_CODE",
                    "drilldown_events": "IDX_DOWNTIME_DATE_LINE_REASON"}.get(qid, "IDX_RUNS_DATE_LINE_SHIFT")
        assert expected in plan_text and "SEARCH" in plan_text, (
            f"Query {qid} EXPLAIN PLAN did not show index search:\n{plan_text}"
        )
