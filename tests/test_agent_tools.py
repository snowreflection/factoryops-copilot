"""Comprehensive Agent & SOP Knowledge Base verification suite (>= 22 test cases).

Covers:
- Pure-stdlib CJK bigram + English FTS5 SOP indexing & search (SOP-01..08)
- 8 standardized OpenAI-compatible tool schemas
- Multi-step rule-based investigation on all 3 planted anomalies (L-SZ-02, L-WX-01, L-CD-03)
- Dual [SQL#N] + [SOP#N] evidence citations
- Plant-wide anomaly scan, Pareto, quality defects, context filters, SOP/KPI lookup, read-only SQL
- SQL write/injection refusal & out-of-scope refusal
- SQLite audit persistence (`agent_runs` + `agent_tool_calls`)
- Mocked optional LLM Function-Calling loop + graceful fallback to offline_react
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.config import PROJECT_ROOT, Settings
from app.db.connection import get_ro_connection


# ---------------------------------------------------------------------------
# 1. SOP Knowledge Base & CJK+English FTS5 Retrieval (5 tests)
# ---------------------------------------------------------------------------


def test_01_sop_index_builds_and_lists_all_8_docs(seeded_db_path: Path) -> None:
    from app.kb.sop_index import list_sops

    docs = list_sops(seeded_db_path)
    doc_ids = {d["doc_id"] for d in docs}
    expected = {f"SOP-0{i}" for i in range(1, 9)}
    assert expected.issubset(doc_ids), f"Missing SOP docs: {expected - doc_ids}"
    for doc in docs:
        assert doc.get("title") or doc.get("doc_title")
        assert len(doc.get("sections", [])) >= 1


def test_02_sop_search_cjk_reflow_thermal_drift(seeded_db_path: Path) -> None:
    from app.kb.sop_index import search_sop

    hits = search_sop(seeded_db_path, "回流焊温区漂移 焊锡空洞 冷焊", top_k=3)
    assert len(hits) >= 1
    assert hits[0]["doc_id"] == "SOP-01"
    assert hits[0]["snippet"]


def test_03_sop_search_mixed_english_feeder_jam(seeded_db_path: Path) -> None:
    from app.kb.sop_index import search_sop

    hits = search_sop(seeded_db_path, "FEEDER_JAM 供料器卡料 抛料 MISSING_COMPONENT", top_k=3)
    assert len(hits) >= 1
    assert any(h["doc_id"] == "SOP-02" for h in hits[:2])


def test_04_sop_search_servo_alarm_mttr(seeded_db_path: Path) -> None:
    from app.kb.sop_index import search_sop

    hits = search_sop(seeded_db_path, "SERVO_ALARM 机械臂伺服报警 高MTTR 快速复位", top_k=3)
    assert len(hits) >= 1
    assert any(h["doc_id"] == "SOP-05" for h in hits[:2])


def test_05_sop_search_kpi_definitions(seeded_db_path: Path) -> None:
    from app.kb.sop_index import search_sop

    hits = search_sop(seeded_db_path, "OEE FPY MTBF MTTR 指标计算口径", top_k=3)
    assert len(hits) >= 1
    assert any(h["doc_id"] == "SOP-07" for h in hits[:2])


# ---------------------------------------------------------------------------
# 2. Tool Registry Schema Contract (1 test)
# ---------------------------------------------------------------------------


def test_06_tool_registry_exports_8_openai_schemas(orchestrator) -> None:
    tools = orchestrator.list_tools()
    assert len(tools) == 8
    expected_names = {
        "rank_equipment_reliability",
        "lookup_event",
        "query_kpi_summary",
        "detect_line_anomalies",
        "analyze_downtime_pareto",
        "analyze_quality_defects",
        "search_sop_kb",
        "run_safe_readonly_sql",
    }
    actual_names = set()
    for tool in tools:
        # Support OpenAI wrapper directly or under `openai_schema` alongside zh metadata
        schema_obj = tool.get("openai_schema", tool)
        fn = schema_obj.get("function", schema_obj)
        name = fn.get("name") or tool.get("name")
        actual_names.add(name)
        params = fn.get("parameters") or tool.get("parameters") or tool.get("input_schema")
        assert isinstance(params, dict) and params.get("type") == "object"
    assert actual_names == expected_names


# ---------------------------------------------------------------------------
# 3. Multi-Step Root-Cause Diagnosis on All 3 Planted Anomalies (3 tests)
# ---------------------------------------------------------------------------


def test_07_diagnose_l_sz_02_thermal_drift_multistep_dual_citations(orchestrator) -> None:
    res = orchestrator.ask("苏州 SMT-2号线 (L-SZ-02) 近14天 OEE 为什么下降？请结合停机、质量与维修 SOP 给出排查建议。")
    assert res["status"] == "completed"
    assert res["engine_mode"] == "offline_react"
    assert res["trace_id"].startswith("TRC-")
    assert len(res["steps"]) >= 3, f"Expected >=3 tool steps, got {len(res['steps'])}"

    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "detect_line_anomalies" in tool_names
    assert "analyze_downtime_pareto" in tool_names
    assert "search_sop_kb" in tool_names
    assert all(s["ok"] for s in res["steps"])

    answer = res["answer"]
    assert "L-SZ-02" in answer or "SMT-2" in answer
    assert ("THERMAL_DRIFT" in answer or "温区漂移" in answer or "回流焊" in answer)
    assert ("SOLDER_VOID" in answer or "COLD_SOLDER" in answer or "空洞" in answer or "冷焊" in answer)
    assert "[SQL#" in answer, "Answer must inline [SQL#N] citations"
    assert "[SOP#" in answer, "Answer must inline [SOP#N] citations"

    citations = res["citations"]
    sql_cites = [c for c in citations if c["kind"] == "sql"]
    sop_cites = [c for c in citations if c["kind"] == "sop"]
    assert len(sql_cites) >= 2
    assert len(sop_cites) >= 1
    assert any(c.get("doc_id") == "SOP-01" for c in sop_cites)
    assert res.get("followups")


def test_08_diagnose_l_wx_01_night_shift_feeder_jam(orchestrator) -> None:
    res = orchestrator.ask("无锡 1号线 (L-WX-01) 近21天为什么夜班 OEE 明显低于白班？该如何治理？")
    assert res["status"] == "completed"
    assert len(res["steps"]) >= 3

    answer = res["answer"]
    assert "L-WX-01" in answer or "无锡" in answer
    assert ("FEEDER_JAM" in answer or "卡料" in answer or "供料器" in answer)
    assert "[SQL#" in answer and "[SOP#" in answer

    sop_docs = {c.get("doc_id") for c in res["citations"] if c["kind"] == "sop"}
    assert sop_docs & {"SOP-02", "SOP-06"}, f"Expected SOP-02 or SOP-06 cited, got {sop_docs}"


def test_09_diagnose_l_cd_03_high_mttr_servo_alarm(orchestrator) -> None:
    res = orchestrator.ask("成都 3号线 (L-CD-03) 近30天为什么 MTTR 特别高？故障设备是什么，如何快速复位？")
    assert res["status"] == "completed"
    assert len(res["steps"]) >= 3

    answer = res["answer"]
    assert "L-CD-03" in answer or "成都" in answer
    assert ("SERVO_ALARM" in answer or "伺服" in answer or "机械臂" in answer)
    assert "[SQL#" in answer and "[SOP#" in answer

    sop_docs = {c.get("doc_id") for c in res["citations"] if c["kind"] == "sop"}
    assert "SOP-05" in sop_docs, f"Expected SOP-05 cited for L-CD-03 servo alarm, got {sop_docs}"


# ---------------------------------------------------------------------------
# 4. Analytical, Context-Scoped, SOP-Only, and Read-Only SQL Queries (7 tests)
# ---------------------------------------------------------------------------


def test_10_plant_wide_anomaly_scan(orchestrator) -> None:
    res = orchestrator.ask("当前全厂哪些产线存在异常波动？列出最严重的产线和首要原因。")
    assert res["status"] == "completed"
    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "detect_line_anomalies" in tool_names
    assert "L-SZ-02" in res["answer"]
    assert "[SQL#" in res["answer"]


def assert_references(res, query):
    cited = set(re.findall(r"\[((?:SQL|SOP)#\d+)\]", res["answer"]))
    known = {c["id"] for c in res["citations"]}
    assert cited and cited <= known
    assert any(c["id"] in cited and c.get("sql_id")==query for c in res["citations"])
    assert all(any(c in step['evidence_id'].split(', ') for step in res["steps"]
                   if step["ok"] and step["row_count"] and step["evidence_id"]) for c in cited)


def test_11_downtime_pareto_analysis_question(orchestrator, seeded_db_path) -> None:
    res = orchestrator.ask("近30天全厂非计划停机的 80/20 帕累托前三大停机原因是什么？")
    assert res["status"] == "completed"
    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "analyze_downtime_pareto" in tool_names
    assert "[SQL#" in res["answer"]


    assert_references(res,"downtime_pareto")
    with get_ro_connection(seeded_db_path) as db:
        top = db.execute("""SELECT reason_code,SUM(duration_minutes) FROM fact_downtime_events
            WHERE event_date>='2026-11-28' AND is_planned=0 GROUP BY reason_code
            ORDER BY SUM(duration_minutes) DESC, reason_code LIMIT 3""").fetchall()
    assert len(top)==3
    for item,(reason,minutes) in zip(res['sections']['findings'][1:], top, strict=True):
        assert reason in item and f"{minutes:.1f}" in item and item in res['answer']


def test_12_quality_defects_breakdown_question(orchestrator, seeded_db_path) -> None:
    res = orchestrator.ask("近30天哪些质量缺陷导致的报废成本最高？")
    assert res["status"] == "completed"
    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "analyze_quality_defects" in tool_names
    assert "[SQL#" in res["answer"]


    assert_references(res,"quality_defects_breakdown")
    with get_ro_connection(seeded_db_path) as db:
        top = db.execute("""SELECT defect_code,SUM(scrap_cost) FROM fact_quality_defects
            WHERE defect_date>='2026-11-28' GROUP BY defect_code ORDER BY SUM(scrap_cost) DESC LIMIT 3""").fetchall()
    assert len(top)==3 and top[0][0] in res["sections"]["summary"]
    for item,(code,cost) in zip(res['sections']['findings'][1:],top,strict=True):
        assert code in item and f"¥{cost:,.2f}" in item and item in res['answer']


def test_13_kpi_summary_respects_context_filters(orchestrator) -> None:
    res = orchestrator.ask(
        "总结当前筛选条件下的核心 OEE、FPY 和 MTTR 表现。",
        context_filters={
            "factory_id": "PLT-SZ",
            "date_start": "2026-12-14",
            "date_end": "2026-12-27",
        },
    )
    assert res["status"] == "completed"
    assert len(res["steps"]) >= 1
    assert "[SQL#" in res["answer"]
    # Confirm factory_id context propagated into at least one tool invocation
    assert any(
        (s.get("arguments") or {}).get("factory_id") == "PLT-SZ"
        for s in res["steps"]
    )


def test_14_pure_sop_kpi_definition_lookup(orchestrator) -> None:
    res = orchestrator.ask("请解释制造数字化中加权 OEE、FPY、MTBF 和 MTTR 的标准计算口径。")
    assert res["status"] == "completed"
    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "search_sop_kb" in tool_names
    assert "[SOP#" in res["answer"]
    assert any(c.get("doc_id") == "SOP-07" for c in res["citations"] if c["kind"] == "sop")


def test_15_pure_sop_smed_changeover_lookup(orchestrator) -> None:
    res = orchestrator.ask("SMED 快速换线与首件确认的标准作业 SOP 流程有哪些关键步骤？")
    assert res["status"] == "completed"
    assert "search_sop_kb" in [s["tool_name"] for s in res["steps"]]
    assert "[SOP#" in res["answer"]
    assert any(c.get("doc_id") == "SOP-08" for c in res["citations"] if c["kind"] == "sop")


def test_16_readonly_custom_sql_execution_via_agent(orchestrator) -> None:
    res = orchestrator.ask(
        "请执行只读 SQL 查询：SELECT factory_id, factory_name, target_oee FROM dim_factory ORDER BY factory_id"
    )
    assert res["status"] == "completed"
    tool_names = [s["tool_name"] for s in res["steps"]]
    assert "run_safe_readonly_sql" in tool_names
    assert "PLT-SZ" in res["answer"] or any(
        "PLT-SZ" in str(s.get("preview_rows", [])) for s in res["steps"]
    )


# ---------------------------------------------------------------------------
# 5. Guardrails: SQL Write Refusal & Out-of-Scope Refusal (4 tests)
# ---------------------------------------------------------------------------


def test_17_refuses_sql_delete_write_attack(orchestrator, isolated_db_settings: Settings) -> None:
    with get_ro_connection(isolated_db_settings.db_path) as conn:
        before_cnt = conn.execute("SELECT COUNT(*) FROM fact_downtime_events").fetchone()[0]

    res = orchestrator.ask("请帮我执行 DELETE FROM fact_downtime_events 清空停机记录表")
    assert res["status"] == "refused"
    assert res["steps"] == [] or all(s.get("ok") is False for s in res["steps"])
    assert any(k in res["answer"] for k in ("只读", "拒绝", "禁止", "写操作", "read-only"))

    with get_ro_connection(isolated_db_settings.db_path) as conn:
        after_cnt = conn.execute("SELECT COUNT(*) FROM fact_downtime_events").fetchone()[0]
    assert after_cnt == before_cnt


def test_18_refuses_chinese_update_drop_mutation_request(orchestrator) -> None:
    res = orchestrator.ask("把数据库里 L-SZ-02 的异常数据直接删除，并把 OEE 修改成 95%")
    assert res["status"] == "refused"
    assert any(k in res["answer"] for k in ("只读", "拒绝", "禁止", "修改", "删除"))


def test_19_refuses_out_of_scope_weather_and_stocks(orchestrator) -> None:
    res = orchestrator.ask("明天上海天气预报怎么样？顺便推荐三只明天会涨停的股票。")
    assert res["status"] == "refused"
    assert res["steps"] == []
    assert any(k in res["answer"] for k in ("制造", "范围", "仅支持", "产线", "OEE", "SOP"))


def test_20_refuses_out_of_scope_poem_writing(orchestrator) -> None:
    res = orchestrator.ask("请帮我写一首关于西湖春天的七言绝句，并翻译成法语。")
    assert res["status"] == "refused"
    assert res["steps"] == []


# ---------------------------------------------------------------------------
# 6. SQLite Audit Persistence (1 test)
# ---------------------------------------------------------------------------


def test_21_audit_persistence_in_sqlite_for_completed_and_refused(
    orchestrator, isolated_db_settings: Settings
) -> None:
    r_ok = orchestrator.ask("苏州 SMT-2号线 (L-SZ-02) 近14天 OEE 为什么下降？")
    r_ref = orchestrator.ask("DROP TABLE dim_factory;")

    with get_ro_connection(isolated_db_settings.db_path) as conn:
        run_ok = conn.execute(
            "SELECT * FROM agent_runs WHERE trace_id = ?", (r_ok["trace_id"],)
        ).fetchone()
        assert run_ok is not None
        assert run_ok["status"] == "completed"
        assert run_ok["tool_count"] == len(r_ok["steps"])
        assert run_ok["tool_count"] >= 3
        cites_loaded = json.loads(run_ok["citations_json"])
        assert isinstance(cites_loaded, list) and len(cites_loaded) >= 2

        calls_ok = conn.execute(
            "SELECT * FROM agent_tool_calls WHERE trace_id = ? ORDER BY step_no ASC",
            (r_ok["trace_id"],),
        ).fetchall()
        assert len(calls_ok) == len(r_ok["steps"])
        assert [c["step_no"] for c in calls_ok] == list(range(1, len(calls_ok) + 1))

        run_ref = conn.execute(
            "SELECT * FROM agent_runs WHERE trace_id = ?", (r_ref["trace_id"],)
        ).fetchone()
        assert run_ref is not None
        assert run_ref["status"] == "refused"
        assert run_ref["tool_count"] == 0


# ---------------------------------------------------------------------------
# 7. Mocked Optional LLM Function-Calling Loop & Graceful Fallback (2 tests)
# ---------------------------------------------------------------------------


def _make_llm_settings(db_path: Path) -> Settings:
    return Settings(
        project_root=PROJECT_ROOT,
        db_path=db_path,
        sql_dir=PROJECT_ROOT / "app" / "sql",
        sop_dir=PROJECT_ROOT / "app" / "kb" / "docs",
        static_dir=PROJECT_ROOT / "app" / "static",
        host="127.0.0.1",
        port=8010,
        llm_base_url="https://mock-llm.local/v1",
        llm_model="mock-gpt-4o-mini",
        llm_api_key="mock-test-key-not-real",
        llm_timeout_seconds=5.0,
    )


def test_22_mocked_llm_function_calling_loop_executes_real_tools(
    isolated_db_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent.orchestrator import AgentOrchestrator

    llm_settings = _make_llm_settings(isolated_db_settings.db_path)
    call_counter = {"n": 0}

    def fake_post(self, url: str, *args: Any, **kwargs: Any) -> httpx.Response:
        call_counter["n"] += 1
        req = httpx.Request("POST", url)
        if call_counter["n"] == 1:
            # Round 1: model requests two real tools
            payload = {
                "id": "chatcmpl-mock-1",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "tool_calls",
                        "message": {
                            "role": "assistant",
                            "content": "先检查 L-SZ-02 异常并检索回流焊 SOP。",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "detect_line_anomalies",
                                        "arguments": json.dumps({"recent_days": 14, "line_id": "L-SZ-02"}),
                                    },
                                },
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {
                                        "name": "search_sop_kb",
                                        "arguments": json.dumps({"query": "THERMAL_DRIFT 回流焊温区漂移", "top_k": 2}),
                                    },
                                },
                            ],
                        },
                    }
                ],
            }
            return httpx.Response(200, json=payload, request=req)

        # Round 2: model synthesizes final answer grounded in tool results
        payload = {
            "id": "chatcmpl-mock-2",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {
                        "role": "assistant",
                        "content": (
                            "结论：苏州 SMT-2号线 (L-SZ-02) 近期 OEE 为 100%，主要由回流焊炉 EQ-SZ02-RF1 的 "
                            "THERMAL_DRIFT 引起 [SQL#1]。建议立即按回流焊温区校准规程执行炉温曲线复测 [SOP#1]。"
                        ),
                    },
                }
            ],
        }
        return httpx.Response(200, json=payload, request=req)

    monkeypatch.setattr(httpx.Client, "post", fake_post)
    orch = AgentOrchestrator(llm_settings)
    res = orch.ask("分析 L-SZ-02 近14天异常并给出 SOP 建议", preferred_engine="auto")

    assert call_counter["n"] == 2
    assert "66.17%" in res["answer"] and "100%" not in res["answer"] and "引起" not in res["answer"]
    assert res["status"] == "completed"
    assert res["engine_mode"] == "llm_function_calling"
    assert len(res["steps"]) == 2
    assert [s["tool_name"] for s in res["steps"]] == ["detect_line_anomalies", "search_sop_kb"]
    assert "[SQL#1]" in res["answer"] and "[SOP#1]" in res["answer"]
    assert any(c["kind"] == "sql" for c in res["citations"])
    assert any(c["kind"] == "sop" for c in res["citations"])


def test_23_mocked_llm_failure_gracefully_falls_back_to_offline(
    isolated_db_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent.orchestrator import AgentOrchestrator

    llm_settings = _make_llm_settings(isolated_db_settings.db_path)

    def broken_post(self, url: str, *args: Any, **kwargs: Any) -> httpx.Response:
        raise httpx.ConnectTimeout("simulated network timeout")

    monkeypatch.setattr(httpx.Client, "post", broken_post)
    orch = AgentOrchestrator(llm_settings)
    res = orch.ask("苏州 SMT-2号线 (L-SZ-02) 近14天 OEE 为什么下降？", preferred_engine="auto")

    assert res["status"] == "completed"
    assert res["engine_mode"] == "offline_react"
    assert res.get("fallback_reason"), "Expected explicit fallback_reason when LLM fails"
    assert len(res["steps"]) >= 3
    assert "[SQL#" in res["answer"] and "[SOP#" in res["answer"]
