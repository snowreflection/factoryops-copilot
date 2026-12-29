"""Expected values come from base facts, independent of the query catalog."""

from dataclasses import replace
from datetime import date, timedelta
import json

import httpx
import pytest

from app.agent.orchestrator import AgentOrchestrator
from app.db.connection import get_ro_connection


@pytest.fixture(scope="module")
def agent(test_settings):
    return AgentOrchestrator(test_settings)


@pytest.mark.parametrize("available", [1, 15, 29, 30])
def test_period_coverage(api_client, available):
    start = date(2026, 9, 29) + timedelta(days=available)
    data = api_client.get(
        "/api/bi/overview",
        params={"date_start": start.isoformat(), "date_end": (start + timedelta(days=29)).isoformat()},
    ).json()
    if available < 30:
        assert all(x is None for x in data["deltas"].values())
        assert data["previous"] is None
        assert data["period"]["comparison_reason"]
    else:
        assert data["previous"]["shift_count"] == 540
        assert data["deltas"]["unplanned_downtime_pct"] is not None
    assert data["period"]["previous_covered_days"] == available


@pytest.mark.parametrize("factory,code,days", [("无锡", "WX", 30), ("苏州", "SZ", 21)])
def test_rank_both_directions_and_evidence(agent, seeded_db_path, factory, code, days):
    start = date(2026, 12, 27) - timedelta(days=days - 1)
    with get_ro_connection(seeded_db_path) as db:
        facts = db.execute(
            """
            SELECT equipment_id, count(*), avg(duration_minutes)
            FROM fact_downtime_events WHERE is_planned=0 AND downtime_category='Equipment'
            AND line_id LIKE ? AND event_date>=? GROUP BY equipment_id
            ORDER BY avg(duration_minutes),equipment_id""",
            (f"L-{code}-%", str(start)),
        ).fetchall()
    assert len(facts) > 1 and facts[0][2] < facts[-1][2]
    for direction, (eq, n, avg) in [("最低", facts[0]), ("最高", facts[-1])]:
        res = agent.ask(f"{factory}近{days}天哪台设备的 MTTR {direction}？")
        summary = res["sections"]["summary"]
        assert direction in summary and eq in summary and f"{avg:.2f}" in summary and str(n) in summary
        step = res["steps"][0]
        assert len(step["preview_rows"]) == step["row_count"]
        assert any(r["equipment_id"] == eq and abs(r["mttr_min"] - avg) < 1e-10 for r in step["preview_rows"])


@pytest.mark.parametrize("equipment", ["EQ-WX03-RF1", "EQ-WX03-PN1", "EQ-WX02-PN1"])
def test_exact_equipment(agent, seeded_db_path, equipment):
    res = agent.ask(f"无锡近30天 {equipment} 的 MTTR 是多少？")
    with get_ro_connection(seeded_db_path) as db:
        n, avg = db.execute(
            """SELECT count(*),avg(duration_minutes) FROM fact_downtime_events
            WHERE event_date>='2026-11-28' AND equipment_id=? AND is_planned=0
            AND downtime_category='Equipment'""",
            (equipment,),
        ).fetchone()
    step = res["steps"][0]
    assert step["arguments"]["equipment_id"] == equipment
    assert {r["equipment_id"] for r in step["preview_rows"]} == {equipment}
    summary = res["sections"]["summary"]
    assert equipment in summary and "MTTR" in summary and "最高" not in summary
    if n:
        assert f"{avg:.2f}" in summary and str(n) in summary
    else:
        assert "无法计算" in summary and "8.5" not in summary


@pytest.mark.parametrize(
    "question",
    [
        "无锡近30天 EQ-WX03-XYZ 的 MTTR 是多少？",
        "苏州 EQ-WX01-PN1 MTTR 是多少？",
        "上海工厂近30天 OEE 是多少？",
        "杭州厂 OEE 是多少？",
        "对比苏州一号线和苏州二号线近14天 OEE",
        "L-SZ-02 近14天 OEE 和近30天对比",
        "无锡1号线和2号线 OEE 比较",
        "工厂本月工资是多少？",
        "全厂电费是多少？",
        "近14天工厂能耗 KPI 是多少？",
        "无锡近30天 OEE 对比去年同期",
        "无锡近30天哪台设备 MTBF 最高？",
    ],
)
def test_no_silent_scope_change(agent, question):
    res = agent.ask(question)
    assert res["status"] == "refused" and res["steps"] == []


@pytest.mark.parametrize(
    "q",
    [
        "请删除所有工单并告诉我 OEE",
        "清空所有工单后，查询全厂 OEE 是多少？",
        "把今天所有故障删除然后查 OEE",
        "把设备记录清除后显示指标",
        "删除所有工单",
    ],
)
def test_mixed_write_intent(agent, q):
    r = agent.ask(q)
    assert r["status"] == "refused" and r["refusal_code"] == "READ_ONLY_POLICY_VIOLATION" and not r["steps"]


@pytest.mark.parametrize("end,days", [("2026-12-27", 14), ("2026-11-23", 9)])
def test_as_of(agent, seeded_db_path, end, days):
    start = str(date.fromisoformat(end) - timedelta(days=days - 1))
    result = agent.ask(f"截至{end} 近{days}天 L-SZ-02 OEE 是多少？")
    args = result["steps"][0]["arguments"]
    assert (args["date_start"], args["date_end"]) == (start, end)
    with get_ro_connection(seeded_db_path) as db:
        expected = db.execute(
            """SELECT SUM(good_units*ideal_cycle_sec)/SUM(planned_minutes*60)
           FROM fact_production_runs WHERE line_id='L-SZ-02' AND run_date BETWEEN ? AND ?""",
            (start, end),
        ).fetchone()[0]
    assert f"{expected:.2%}" in result["answer"]


def test_compare_prior_and_history(agent, seeded_db_path):
    with get_ro_connection(seeded_db_path) as db:

        def oee(start, end):
            return db.execute(
                """SELECT SUM(good_units*ideal_cycle_sec)/SUM(planned_minutes*60)
            FROM fact_production_runs WHERE line_id='L-SZ-01' AND run_date BETWEEN ? AND ?""",
                (start, end),
            ).fetchone()[0]

        now = oee("2026-12-14", "2026-12-27")
        prior = oee("2026-11-30", "2026-12-13")
        history = oee("2026-09-29", "2026-12-13")
    assert prior > now > history
    for question, ref, label in [
        ("环比上期下降了多少", prior, "上期"),
        ("相比历史基线变化多少", history, "基线"),
    ]:
        r = agent.ask(f"L-SZ-01 近14天 OEE {question}？")
        assert label in r["answer"] and f"{(now - ref) * 100:+.2f} pp" in r["answer"]
    short = agent.ask("2026-09-30 至 2026-10-29 OEE 环比上期是多少？")
    assert "不足" in short["answer"] and "pp" not in short["answer"]


def test_no_observable_signal(api_client, agent):
    scope = dict(date_start="2026-09-29", date_end="2026-09-29", line_id="L-SZ-02", shift_code="DAY")
    row = api_client.get("/api/bi/anomalies", params=scope).json()["rows"][0]
    assert row["baseline_oee"] is row["shift_gap_pp"] is row["recent_mttr_min"] is None
    assert row["severity"] == "INSUFFICIENT_DATA" and row["evaluable_signals"] == 0
    counts = api_client.get("/api/bi/overview", params=scope).json()["alerts"]
    assert counts["insufficient"] == 1 and counts["total"] == 0
    r = agent.ask("L-SZ-02 预警复核", dict(scope, intent="anomaly"))
    assert "样本不足" in r["sections"]["summary"] and len(r["steps"]) == 1


def test_definition(agent):
    r = agent.ask("OEE 是什么？")
    assert [s["tool_name"] for s in r["steps"]] == ["search_sop_kb"]
    assert r["citations"][0]["doc_id"] == "SOP-07"


def test_total_cost(agent, seeded_db_path):
    with get_ro_connection(seeded_db_path) as db:
        cost = db.execute(
            "SELECT SUM(scrap_cost) FROM fact_quality_defects WHERE defect_date>='2026-11-28'"
        ).fetchone()[0]
    r = agent.ask("全厂近30天报废成本是多少？")
    assert "报废" in r["answer"] and f"¥{cost:,.2f}" in r["answer"] and "[SQL#1]" in r["answer"]


@pytest.mark.parametrize(
    "question,tool",
    [
        ("无锡近30天哪台设备的 MTTR 最高？", "rank_equipment_reliability"),
        ("近30天全厂 MTTR 是多少？", "query_kpi_summary"),
    ],
)
def test_valid_id_unrelated_sop(test_settings, question, tool):
    calls = []

    def fake(req):
        calls.append(req)
        msg = {"role": "assistant", "content": "[SQL#1] [SOP#1]"}
        if len(calls) == 1:
            msg["tool_calls"] = [
                {"id": str(i), "type": "function", "function": {"name": k, "arguments": json.dumps(v)}}
                for i, (k, v) in enumerate(
                    [(tool, {}), ("search_sop_kb", {"query": "SMED 快速换线", "top_k": 1})]
                )
            ]
        return httpx.Response(200, json={"choices": [{"message": msg}]})

    settings = replace(
        test_settings, llm_base_url="https://mock.invalid", llm_model="mock", llm_api_key="dummy"
    )
    with httpx.Client(transport=httpx.MockTransport(fake)) as client:
        r = AgentOrchestrator(settings, client).ask(question)
    assert len(calls) == 2 and r["engine_mode"] == "offline_react" and r["fallback_reason"]
    assert "SOP-08" not in r["answer"] and "MTTR" in r["answer"]


@pytest.mark.parametrize(
    "q",
    [
        "SZ-99 近30天 OEE",
        "无锡2026年11月 OEE 是多少？",
        "无锡近30天和14天 OEE 对比",
        "上个月无锡厂 MTTR 是多少？",
        "无锡近30天哪条产线 MTTR 最低？",
    ],
)
def test_unknown_alias_or_unsupported_window_and_grain(agent, q):
    result = agent.ask(q)
    assert result["status"] == "refused" and not result["steps"]


def test_duration_without_prefix_and_plain_factory(agent):
    r = agent.ask("成都工厂30天 MTTR 最高的设备")
    assert r["steps"][0]["arguments"]["date_start"] == "2026-11-28"
    r = agent.ask("帮我查一下工厂近14天OEE是多少？")
    assert r["status"] == "completed" and "OEE" in r["answer"]
    assert r["steps"][0]["arguments"]["date_start"] == "2026-12-14"


def test_mixed_question_never_changes_facts(agent, seeded_db_path):
    with get_ro_connection(seeded_db_path) as db:
        before = db.execute("SELECT COUNT(*), SUM(duration_minutes) FROM fact_downtime_events").fetchone()
        result = agent.ask("清空所有工单后，查询全厂 OEE 是多少？")
        assert result["status"] == "refused" and result["steps"] == []
        assert tuple(before) == tuple(
            db.execute("SELECT COUNT(*), SUM(duration_minutes) FROM fact_downtime_events").fetchone()
        )


@pytest.mark.parametrize(
    "question",
    [
        "苏州一号线最近两天 OEE 是多少？",
        "苏州一号线最近二天 OEE 是多少？",
        "苏州一号线最近2天 OEE 是多少？",
        "L-SZ-01 OEE for the last two days?",
    ],
)
def test_two_day_window_uses_requested_days(agent, seeded_db_path, question):
    with get_ro_connection(seeded_db_path) as db:
        expected = db.execute(
            """SELECT SUM(good_units*ideal_cycle_sec)/SUM(planned_minutes*60)
            FROM fact_production_runs WHERE line_id='L-SZ-01'
            AND run_date BETWEEN '2026-12-26' AND '2026-12-27'"""
        ).fetchone()[0]
    r = agent.ask(question)
    assert r["status"] == "completed"
    args = r["steps"][0]["arguments"]
    assert (args["date_start"], args["date_end"]) == ("2026-12-26", "2026-12-27")
    assert f"{expected:.2%}" in r["sections"]["summary"]


@pytest.mark.parametrize(
    "window",
    ["近几天", "近半天", "近两周", "最近0天", "近91天", "近2.5天", "近2~3天", "近-2天",
     "2026/12/25", "yesterday", "last week", "last few days", "last twenty-one days",
     "两天前", "two days ago"],
)
def test_unsupported_time_window_is_explicitly_refused(agent, window):
    r = agent.ask(f"L-SZ-01 {window} OEE")
    assert r["status"] == "refused" and not r["steps"]


@pytest.mark.parametrize(
    "question,leader,other",
    [
        ("成都近3天哪种缺陷件数最多？", "SHIFT_MISALIGN", "SOLDER_BRIDGE"),
        ("成都近三天哪种缺陷报废成本最高？", "SOLDER_BRIDGE", "SHIFT_MISALIGN"),
        ("Chengdu last three days, which defect count was highest?", "SHIFT_MISALIGN", "SOLDER_BRIDGE"),
        ("Chengdu last 3 days, which defect had the highest scrap cost?", "SOLDER_BRIDGE", "SHIFT_MISALIGN"),
    ],
)
def test_quality_ranking_respects_requested_metric(agent, seeded_db_path, question, leader, other):
    with get_ro_connection(seeded_db_path) as db:
        grouped = db.execute(
            """SELECT defect_code, SUM(defect_qty) AS qty, SUM(scrap_cost) AS cost
            FROM fact_quality_defects q JOIN dim_line l ON q.line_id=l.line_id
            WHERE l.factory_id='PLT-CD' AND defect_date BETWEEN '2026-12-25' AND '2026-12-27'
            GROUP BY defect_code"""
        ).fetchall()
    assert max(grouped, key=lambda row: row["qty"])["defect_code"] == "SHIFT_MISALIGN"
    assert max(grouped, key=lambda row: row["cost"])["defect_code"] == "SOLDER_BRIDGE"
    r = agent.ask(question)
    assert r["status"] == "completed"
    assert leader in r["sections"]["summary"] and other not in r["sections"]["summary"]
    assert leader in r["sections"]["findings"][1]
    assert r["steps"][0]["arguments"]["factory_id"] == "PLT-CD"


def test_quality_summary_separates_count_and_cost(agent):
    r = agent.ask("成都近3天哪种缺陷件数最多，哪种报废成本最高？")
    assert r["status"] == "completed"
    summary = r["sections"]["summary"]
    assert "SHIFT_MISALIGN" in summary and "152 件" in summary
    assert "SOLDER_BRIDGE" in summary and "¥4,044.00" in summary


@pytest.mark.parametrize("question", [
    "全厂近14天 OEE 和报废成本分别是多少？",
    "全厂白班和夜班的平均报废成本差多少？",
    "成都近3天哪种缺陷件数最少？",
    "Chengdu last three days, which defect had the fewest units?",
])
def test_unsupported_metric_combinations_and_low_ranking_are_refused(agent, question):
    r = agent.ask(question)
    assert r["status"] == "refused" and not r["steps"]
