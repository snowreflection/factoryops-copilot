"""Counterexamples from the independent audit, with raw-fact oracles."""

import csv
import io
import sqlite3
from unittest.mock import patch

import httpx
import pytest

from app.agent.orchestrator import AgentOrchestrator
from app.db.connection import get_ro_connection
from app.db.seed_data import ensure_database_ready, generate_seed_database
from tests.test_agent_tools import _make_llm_settings


def test_mixed_cycles(query_catalog):
    row = query_catalog.run_named_query(
        "kpi_overview",
        dict(date_start="2026-12-17", date_end="2026-12-17", factory_id="PLT-SZ", shift_code="DAY"),
    )["rows"][0]
    assert row["quality_fpy"] == pytest.approx(5123 / 5322, abs=5e-5)
    assert row["quality_oee"] == pytest.approx(67788 / 70268, abs=5e-5)
    assert row["oee"] == pytest.approx(67788 / 86400, abs=5e-5)
    assert abs(row["availability"] * row["performance"] * row["quality_fpy"] - row["oee"]) > 0.001


def test_reconcile_every_run(seeded_db_path):
    with get_ro_connection(seeded_db_path) as db:
        assert (
            db.execute("""
            SELECT count(*) FROM (
              SELECT r.run_id FROM fact_production_runs r JOIN dim_product p USING(product_id)
              LEFT JOIN fact_quality_defects q ON q.run_id=r.run_id GROUP BY r.run_id
              HAVING abs(sum(q.scrap_cost)-r.scrap_units*p.unit_std_cost)>.001
            )""").fetchone()[0]
            == 0
        )
        assert (
            db.execute("""SELECT count(*) FROM fact_downtime_events
            WHERE reason_code='AOI_FALSE_CALL' AND equipment_id NOT LIKE '%AO1'""").fetchone()[0]
            == 0
        )


def test_read_error_never_resets(seeded_db_path, test_settings):
    with (
        patch("app.db.seed_data.generate_seed_database", side_effect=AssertionError("reset")),
        patch("sqlite3.connect", side_effect=sqlite3.OperationalError("locked")),
        pytest.raises(sqlite3.OperationalError, match="locked"),
    ):
        ensure_database_ready(seeded_db_path, test_settings.sop_dir)


def test_unrelated_database_survives_even_explicit_reset(tmp_path):
    path = tmp_path / "foreign.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE sentinel(id INTEGER)")
    db.close()
    before = path.read_bytes()
    with pytest.raises(ValueError):
        generate_seed_database(path, reset=True)
    assert path.read_bytes() == before


def test_historical_scope_and_missing_baseline(api_client):
    args = dict(date_end="2026-10-05", line_id="L-SZ-02")
    a = api_client.get("/api/bi/anomalies", params=dict(args, recent_days=7)).json()["rows"][0]
    l = api_client.get("/api/bi/lines", params=dict(args, date_start="2026-09-29")).json()["rows"][0]
    assert a["recent_oee"] == l["oee"] == 0.8847
    assert a["baseline_oee"] is None and a["oee_drop_pp"] is None
    res = api_client.post(
        "/api/agent/ask",
        json=dict(question="OEE 为什么下降？", context_filters=dict(args, date_start="2026-09-29")),
    ).json()
    assert "基线" in res["answer"]
    assert res["steps"][0]["arguments"]["date_end"] == args["date_end"]


def test_sparse_calendar_and_missing_shift(api_client):
    params = dict(line_id="L-SZ-02", product_id="PRD-AUTO-ECU", shift_code="DAY")
    rows = api_client.get("/api/bi/trend", params=params).json()["rows"]
    dec12 = next(r for r in rows if r["run_date"] == "2026-12-12")
    assert dec12["oee_wow_pp"] is None and dec12["oee_dod_pp"] is None
    window = [r["oee"] for r in rows if "2026-12-06" <= r["run_date"] <= "2026-12-12"]
    assert len(window) == 4
    assert dec12["oee_ma7"] == pytest.approx(sum(window) / 4, abs=0.0001)
    row = api_client.get("/api/bi/lines", params=params).json()["rows"][0]
    assert row["night_oee"] is None and row["day_night_gap_pp"] is None


def test_warning_is_not_stable(api_client):
    rows = api_client.get("/api/bi/anomalies?recent_days=7").json()["rows"]
    assert any(r["severity"] == "WARNING" for r in rows)
    assert all((r["severity"] == "NORMAL") == (r["anomaly_type"] == "STABLE") for r in rows)


def test_no_phantom_data(api_client):
    filters = dict(line_id="L-SZ-02", product_id="PRD-PSU-3K")
    data = api_client.get("/api/bi/overview", params=filters).json()
    assert data["current"] is None and data["alerts"]["total"] == 0
    assert api_client.get("/api/bi/anomalies", params=filters).json()["rows"] == []
    res = api_client.post(
        "/api/agent/ask", json=dict(question="OEE 为什么下降？", context_filters=filters)
    ).json()
    assert "无数据" in res["answer"] and "CRITICAL" not in res["answer"]
    assert len(res["steps"]) == 1


def test_normal_line_rejects_premise(orchestrator):
    a = orchestrator.ask("L-SZ-01 近14天 OEE 为什么下降？")
    assert "未发现" in a["answer"] and "+0.42" in a["answer"]
    assert "激增" not in a["answer"] and len(a["steps"]) == 1
    b = orchestrator.ask("L-SZ-01 近7天白夜班 OEE 对比")
    assert "+4.74" in b["answer"] and "显著" not in b["answer"]


@pytest.mark.parametrize(
    "question",
    [
        "写一首诗赞美工厂",
        "L-SZ-99 近14天 OEE 是多少？",
        "PLT-ZZ 产线异常",
        "工厂有食堂吗？",
        "苏州和成都 OEE 对比",
    ],
)
def test_refuse_bad_scope(orchestrator, question):
    result = orchestrator.ask(question)
    assert result["status"] == "refused" and not result["steps"]


@pytest.mark.parametrize("response", ["OEE 为100%，已解决。", "OEE 为100% [SQL#99] [SOP#99]"])
def test_no_unverified_llm_answers(isolated_db_settings, response):
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {"content": response}}]})
    )
    with httpx.Client(transport=transport) as client:
        res = AgentOrchestrator(_make_llm_settings(isolated_db_settings.db_path), client).ask(
            "L-SZ-02 近14天 OEE 为什么下降？"
        )
    assert res["engine_mode"] == "offline_react" and res["fallback_reason"]
    assert response not in res["answer"] and "66.17%" in res["answer"]


def test_export_all(api_client, seeded_db_path):
    data = api_client.get("/api/bi/export.csv?date_start=2026-09-29")
    with get_ro_connection(seeded_db_path) as db:
        expected = {r[0] for r in db.execute("SELECT event_id FROM fact_downtime_events")}
    rows = list(csv.DictReader(io.StringIO(data.content.decode("utf-8-sig"))))
    assert len(rows) == len(expected) and {r["event_id"] for r in rows} == expected


def test_machine_ranking_is_not_line_ranking(orchestrator, isolated_db_settings):
    result = orchestrator.ask("无锡近30天哪台设备的 MTTR 最高？")
    assert result["steps"][0]["tool_name"] == "rank_equipment_reliability"
    with get_ro_connection(isolated_db_settings.db_path) as db:
        for predicate, name, count in [
            ("", "EQ-WX03-RF1", 17),
            (" AND downtime_category='Equipment'", "EQ-WX01-PN1", 91),
        ]:
            row = db.execute(
                """SELECT equipment_id,count(*),avg(duration_minutes)
                FROM fact_downtime_events WHERE is_planned=0 AND line_id LIKE 'L-WX%'
                AND event_date>='2026-11-28'"""
                + predicate
                + " GROUP BY equipment_id ORDER BY avg(duration_minutes) DESC LIMIT 1"
            ).fetchone()
            assert (row[0], row[1]) == (name, count)
            assert name in result["answer"] and f"{row[2]:.2f}" in result["answer"]


def test_unequal_shift_durations(isolated_db_settings):
    from app.db.connection import get_rw_connection
    from app.db.query_catalog import QueryCatalog

    s = isolated_db_settings
    with get_rw_connection(s.db_path) as db:
        db.execute("""UPDATE fact_production_runs SET planned_minutes=360,operating_minutes=360-downtime_minutes,
                    total_units=1100,good_units=900,scrap_units=100,rework_units=100
                    WHERE line_id='L-SZ-03' AND run_date='2026-12-17' AND shift_code='DAY'""")
        a, b = db.execute("""SELECT sum(ideal_cycle_sec*good_units)/60/sum(planned_minutes),
                        avg(ideal_cycle_sec*good_units/60/planned_minutes)
                        FROM fact_production_runs WHERE line_id LIKE 'L-SZ%' AND run_date='2026-12-17'
                        AND shift_code='DAY'""").fetchone()
    row = QueryCatalog(s.db_path, s.sql_dir).run_named_query(
        "kpi_overview",
        dict(date_start="2026-12-17", date_end="2026-12-17", factory_id="PLT-SZ", shift_code="DAY"),
    )["rows"][0]
    assert abs(a - b) > 0.001
    assert abs(row["oee"] - a) < 1e-12
    assert abs(row["availability"] * row["performance"] * row["quality_oee"] - a) < 1e-12


def test_scoped_history_and_protected_initialization(isolated_db_settings):
    s = isolated_db_settings
    orch = AgentOrchestrator(s)
    answer = orch.ask(
        "近14天 OEE 下降？", dict(line_id="L-SZ-02", product_id="PRD-AUTO-ECU", shift_code="DAY")
    )
    for step in answer["steps"]:
        if step["sql_id"]:
            assert step["arguments"]["product_id"] == "PRD-AUTO-ECU"
            assert step["arguments"]["shift_code"] == "DAY"
            assert step["arguments"]["date_start"] == "2026-12-14"
    ensure_database_ready(s.db_path, s.sop_dir)
    with get_ro_connection(s.db_path) as db:
        assert (
            db.execute("SELECT count(*) FROM agent_runs WHERE trace_id=?", (answer["trace_id"],)).fetchone()[
                0
            ]
            == 1
        )
    with pytest.raises(FileExistsError):
        generate_seed_database(s.db_path)
    generate_seed_database(s.db_path, reset=True)
    ensure_database_ready(s.db_path, s.sop_dir)
    with get_ro_connection(s.db_path) as db:
        assert db.execute("SELECT count(*) FROM agent_runs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM sop_sections").fetchone()[0] == 29


@pytest.mark.parametrize("days", [14, 30, 90])
def test_named_replay_matches_catalog(api_client, query_catalog, days, seeded_db_path):
    from datetime import date, timedelta

    params = dict(date_start=str(date(2026, 12, 27) - timedelta(days=days - 1)), date_end="2026-12-27")
    for entry in query_catalog.list_queries():
        qid = entry["query_id"]
        response = api_client.post("/api/sql/named/" + qid, json=params)
        assert response.status_code == 200
        data = response.json()
        assert data["rows"] == query_catalog.run_named_query(qid, params)["rows"]
        assert data["explain_plan"] and data["ok"]
        if qid == "oee_daily_trend":
            with get_ro_connection(seeded_db_path) as db:
                raw = db.execute(
                    """SELECT run_date,good_units,ideal_cycle_sec,planned_minutes
                     FROM fact_production_runs WHERE run_date BETWEEN ? AND ?""",
                    (params["date_start"], params["date_end"]),
                ).fetchall()
            daily = {}
            for day, good, cycle, planned in raw:
                bucket = daily.setdefault(day, [0, 0])
                bucket[0] += good * cycle
                bucket[1] += planned * 60
            assert [r["run_date"] for r in data["rows"]] == sorted(daily)
            assert len(daily) == days
            ratios = [a / b for a, b in (daily[k] for k in sorted(daily))]
            for i, row in enumerate(data["rows"]):
                window = ratios[max(0, i - 6) : i + 1]
                assert abs(row["oee"] - ratios[i]) <= 5.00001e-5
                assert abs(row["oee_ma7"] - sum(window) / len(window)) <= 5.00001e-5
    assert api_client.post("/api/sql/named/kpi_overview", json={"sql": "SELECT 1"}).status_code == 422
    assert api_client.post("/api/sql/named/unknown", json={}).status_code == 404


def test_authorization_at_database_layer(seeded_db_path):
    from app.db.sql_guard import _authorize_read

    with get_ro_connection(seeded_db_path) as db:
        db.set_authorizer(_authorize_read)
        assert db.execute("SELECT count(*) FROM v_daily_line_oee").fetchone()[0] == 1620
        with pytest.raises(sqlite3.DatabaseError):
            db.execute("SELECT count(*) FROM agent_runs")


def test_lab_samples_reconcile_with_facts(api_client, seeded_db_path):
    samples = api_client.get("/api/sql/schema").json()["sample_queries"]
    results = {}
    for sample in samples:
        response = api_client.post("/api/sql/execute", json={"sql": sample["sql"]})
        if sample["is_guardrail_demo"]:
            assert response.status_code == 400
            continue
        assert response.status_code == 200, (sample["id"], response.text)
        results[sample["id"]] = response.json()["rows"]
        assert results[sample["id"]]
    assert len(results) == 7
    with get_ro_connection(seeded_db_path) as db:
        expected = db.execute("""
            SELECT equipment_id, COUNT(*), AVG(duration_minutes)
            FROM fact_downtime_events
            WHERE is_planned=0 AND downtime_category='Equipment' AND event_date>='2026-11-28'
            GROUP BY equipment_id ORDER BY AVG(duration_minutes) DESC, equipment_id LIMIT 10
        """).fetchall()
    actual = results["equipment_mttr_top10"]
    assert len(actual) == len(expected) == 10
    for row, (equipment, count, minutes) in zip(actual, expected):
        assert (row["equipment_id"], row["failure_count"]) == (equipment, count)
        assert row["mttr_min"] == pytest.approx(minutes, abs=1e-10)
    for row in results["weighted_oee_by_factory"]:
        assert (
            abs(row["availability"] * row["performance"] * row["quality_oee"] - row["weighted_oee"]) < 1e-10
        )
    trend = results["rolling_7d_oee_ma"]
    assert len(trend) == 30 and trend[-1]["dod_pp"] is None


def test_event_requires_id_and_explicit_window_overrides_dashboard(orchestrator):
    bad = orchestrator.ask("查询工单", {"intent": "event"})
    assert bad["status"] == "refused" and bad["steps"] == []
    res = orchestrator.ask("过去7天 FPY 是多少？", {"date_start": "2026-11-28", "date_end": "2026-12-27"})
    assert res["steps"][0]["arguments"]["date_start"] == "2026-12-21"
    assert res["steps"][0]["arguments"]["date_end"] == "2026-12-27"
