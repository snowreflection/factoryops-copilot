"""Playwright end-to-end UI tests for desktop Power BI app & mobile architecture HTML.

Covers PLAN.md A4, A5, A6, A7:
- Desktop (1440x900): simulated banner, 5 KPI cards, 4 native SVG charts, global slicer,
  chart click cross-filtering (line bar, Pareto bar, heatmap cell) + chip reset,
  View-SQL drawer + sandbox handoff, one-click "Diagnose with Agent" + multi-step
  Tool Trace + clickable [SQL#]/[SOP#] citations, SQL sandbox valid query + blocked DELETE,
  zero unexpected console/page errors, and zero external network requests.
- Mobile (390x844): docs/architecture.html loads offline with zero external requests,
  scrollWidth <= clientWidth (strict zero horizontal overflow), all inline SVGs rendered,
  bilingual pitch & 12-question accordions interactive, zero console/page errors.
"""

from __future__ import annotations

from urllib.parse import urlparse

import pytest
from playwright.sync_api import sync_playwright
from scripts.browser import launch_browser

from app.config import PROJECT_ROOT

pytestmark = pytest.mark.e2e


def _is_external_url(url: str) -> bool:
    if url.startswith(("data:", "blob:", "about:", "file:")):
        return False
    parsed = urlparse(url)
    return parsed.hostname not in (None, "127.0.0.1", "localhost")


def test_desktop_full_bi_agent_sql_e2e_flow(live_server_url: str) -> None:
    console_errors: list[str] = []
    page_errors: list[str] = []
    external_requests: list[str] = []

    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()

        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "request",
            lambda req: external_requests.append(req.url) if _is_external_url(req.url) else None,
        )

        # 1. Load Dashboard & Verify Simulated-Data Banner + 5 KPI Cards + 4 SVGs
        page.goto(live_server_url, wait_until="networkidle")
        page.wait_for_selector("#chart-oee-trend svg", timeout=10000)
        page.wait_for_selector("#chart-line-ranking svg", timeout=10000)
        page.wait_for_selector("#chart-downtime-pareto svg", timeout=10000)
        page.wait_for_selector("#chart-shift-heatmap svg", timeout=10000)

        sim_banner = page.locator(".sim-banner").inner_text()
        assert ("模拟" in sim_banner or "SIMULATED" in sim_banner.upper()) and "20261228" in sim_banner

        # Confirm KPI cards populated with real numbers (no -- / NaN / undefined)
        page.wait_for_function(
            "() => !document.getElementById('kpi-oee-val').textContent.includes('--')",
            timeout=10000,
        )
        oee_before = page.locator("#kpi-oee-val").inner_text()
        assert oee_before == "83.8%"
        body_text = page.locator("body").inner_text()
        assert "NaN" not in body_text and "undefined" not in body_text

        # Verify all 4 chart SVGs have non-zero rendered bounding boxes
        for chart_id in (
            "#chart-oee-trend",
            "#chart-line-ranking",
            "#chart-downtime-pareto",
            "#chart-shift-heatmap",
        ):
            box = page.locator(f"{chart_id} svg").bounding_box()
            assert box is not None and box["width"] >= 200 and box["height"] >= 120, (
                f"Chart {chart_id} SVG not rendered cleanly: {box}"
            )

        # 2. Test Global Slicers (14D Preset & Factory Select & Reset)
        page.locator("#preset-14d").click()
        page.wait_for_timeout(500)
        page.locator("#filter-factory").select_option("PLT-SZ")
        page.wait_for_timeout(500)
        assert page.locator(".filter-chip", has_text="PLT-SZ").count() == 1

        page.locator("#btn-reset-filters").click()
        page.wait_for_timeout(500)
        assert page.locator(".filter-chip").count() == 0

        # 3. Test Cross-Filtering by Clicking Charts (Line Ranking, Pareto, Heatmap)
        page.locator("#chart-line-ranking svg g[data-line-id='L-SZ-02']").click()
        page.wait_for_timeout(500)
        assert page.locator(".filter-chip", has_text="L-SZ-02").count() == 1

        assert page.locator("#kpi-oee-val").inner_text() == "77.7%"
        page.locator("#filter-product").select_option("PRD-PSU-3K")
        page.wait_for_function("() => document.querySelector('#kpi-oee-breakdown').textContent === '无数据'")
        for field in ("kpi-oee-val", "kpi-fpy-sub", "kpi-dt-sub", "kpi-mtbf-sub", "kpi-alerts-val"):
            assert page.locator("#" + field).inner_text() == "--"
        assert page.locator("#kpi-oee-delta").inner_text() == "无数据"
        assert page.locator(".btn-diagnose").count() == 0
        page.locator("#filter-product").select_option("")
        page.wait_for_function("() => document.querySelector('#kpi-oee-val').textContent === '77.7%'")

        # Click a Pareto bar to cross-filter drilldown events
        page.locator("#chart-downtime-pareto svg g[data-reason-code='THERMAL_DRIFT']").click()
        page.wait_for_timeout(500)
        assert page.locator(".filter-chip", has_text="THERMAL_DRIFT").count() == 1
        assert page.locator("#subtab-events.is-active").count() == 1

        # Click a Heatmap cell (L-WX-01 NIGHT) after resetting
        page.locator("#btn-reset-filters").click()
        page.wait_for_timeout(500)
        page.locator("#chart-shift-heatmap svg g[data-line-id='L-WX-01'][data-shift='NIGHT']").click()
        page.wait_for_timeout(500)
        assert page.locator(".filter-chip", has_text="L-WX-01").count() == 1
        assert page.locator(".filter-chip", has_text="NIGHT").count() == 1

        page.locator("#btn-reset-filters").click()
        page.wait_for_timeout(500)

        # 4. Test View-SQL Slide-Over Drawer + Handoff to SQL Sandbox
        page.locator("button[data-sql-id='downtime_pareto']").click()
        page.wait_for_selector("#sql-drawer:not(.is-hidden)", timeout=5000)
        drawer_code = page.locator("#sql-drawer-code").inner_text()
        assert "WITH filtered_dt" in drawer_code and "OVER" in drawer_code
        page.locator("#btn-drawer-open-sandbox").click()
        page.wait_for_selector("#view-sql.is-active", timeout=5000)
        page.wait_for_function(
            "() => document.getElementById('sql-result-table').innerText.includes('THERMAL_DRIFT') || document.getElementById('sql-result-table').innerText.includes('FEEDER_JAM')",
            timeout=10000,
        )

        # Return to Dashboard and test One-Click "让 Agent 诊断此异常" button
        page.locator("#tab-dashboard").click()
        page.wait_for_selector("#view-dashboard.is-active", timeout=5000)
        page.locator("#subtab-anomalies").click()
        page.wait_for_selector("#drilldown-table-container .btn-diagnose", timeout=5000)
        with page.expect_response("**/api/agent/ask") as response:
            page.locator("#drilldown-table-container .btn-diagnose").first.click()
        trace = response.value.json()["steps"]
        assert trace[0]["tool_name"] == "detect_line_anomalies"
        assert trace[0]["arguments"]["recent_start"] == "2026-11-28"
        assert trace[1]["arguments"]["date_start"] == trace[0]["arguments"]["recent_start"]
        page.wait_for_selector("#view-agent.is-active", timeout=5000)

        page.wait_for_function(
            "() => document.querySelectorAll('#inspector-panel-trace .trace-step').length >= 3",
            timeout=15000,
        )
        msg_text = page.locator("#agent-messages").inner_text()
        trace_text = page.locator("#inspector-panel-trace").inner_text()
        assert "[SQL#1]" in msg_text and "[SOP#1]" in msg_text
        assert "detect_line_anomalies" in trace_text and "analyze_quality_defects" in trace_text
        assert "analyze_downtime_pareto" in trace_text
        assert "search_sop_kb" in trace_text
        assert page.locator("#inspector-panel-trace .citation-card").count() >= 3

        # Exercise the actual event button, including the selected work order, not a guessed intent.
        page.locator("#tab-dashboard").click()
        page.locator("#subtab-events").click()
        with page.expect_response("**/api/agent/ask") as response:
            page.locator(".btn-diagnose").first.click()
        event = response.value.json()
        assert event["steps"][0]["tool_name"] == "lookup_event"
        selected = event["steps"][0]["arguments"]["event_id"]
        assert selected and event["steps"][0]["preview_rows"][0]["event_id"] == selected

        # 6. Test SQL Sandbox View: Valid SELECT + EXPLAIN + Blocked DELETE Demo
        page.locator("#tab-sql").click()
        page.wait_for_selector("#view-sql.is-active", timeout=5000)
        page.wait_for_selector("#sql-schema-tree .schema-details", timeout=5000)

        page.locator("#sql-editor").fill(
            "SELECT factory_id, factory_name, target_oee FROM dim_factory ORDER BY factory_id;"
        )
        page.locator("#btn-sql-run").click()
        page.wait_for_function(
            "() => document.getElementById('sql-result-table').innerText.includes('PLT-SZ')",
            timeout=10000,
        )
        assert page.locator("#sql-explain-card:not(.is-hidden)").count() == 1

        # Snapshot console errors BEFORE intentional 400 DELETE security block demo
        pre_block_console_errors = list(console_errors)

        page.locator("#btn-sql-demo-delete").click()
        page.wait_for_selector("#sql-error-banner:not(.is-hidden)", timeout=5000)
        err_banner_text = page.locator("#sql-error-banner").inner_text()
        assert any(tok in err_banner_text for tok in ("FORBIDDEN", "拦截", "只读", "DELETE"))

        browser.close()

    assert external_requests == [], f"External network requests forbidden: {external_requests}"
    assert page_errors == [], f"Uncaught page errors: {page_errors}"
    assert pre_block_console_errors == [], f"Console errors during desktop flow: {pre_block_console_errors}"


def test_mobile_architecture_html_zero_overflow_offline_and_interactive() -> None:
    arch_file = PROJECT_ROOT / "docs" / "architecture.html"
    assert arch_file.exists(), "docs/architecture.html must exist"
    file_url = arch_file.resolve().as_uri()

    console_errors: list[str] = []
    page_errors: list[str] = []
    external_requests: list[str] = []

    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        page = context.new_page()

        page.on(
            "console",
            lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
        )
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        page.on(
            "request",
            lambda req: external_requests.append(req.url) if _is_external_url(req.url) else None,
        )

        page.goto(file_url, wait_until="load")
        page.wait_for_timeout(400)

        # 1. Strict zero horizontal overflow at 390x844
        metrics = page.evaluate(
            """() => ({
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth,
                bodyScrollWidth: document.body.scrollWidth,
                bodyClientWidth: document.body.clientWidth
            })"""
        )
        assert metrics["scrollWidth"] <= metrics["clientWidth"], (
            f"Mobile horizontal overflow detected at 390x844: {metrics}"
        )

        # 2. All inline SVGs rendered properly with positive dimensions
        svg_count = page.locator("svg").count()
        assert svg_count >= 2, f"Expected >=2 inline architecture/ER SVGs, found {svg_count}"
        for i in range(svg_count):
            box = page.locator("svg").nth(i).bounding_box()
            assert box is not None and box["width"] > 100 and box["height"] > 60, (
                f"Inline SVG #{i} failed to render cleanly: {box}"
            )

        for width in [320, 360, 430, 390]:
            page.set_viewport_size({"width": width, "height": 844})
            assert page.evaluate("""() => document.documentElement.scrollWidth <= innerWidth &&
                [...document.querySelectorAll('pre,svg')].every(e => e.scrollWidth <= e.clientWidth
                && e.clientWidth <= e.parentElement.clientWidth) &&
                [...document.querySelectorAll('svg text')].every(t => {
                    const el=t.getBoundingClientRect(), frame=t.ownerSVGElement.getBoundingClientRect();
                    return parseFloat(getComputedStyle(t).fontSize)*t.getScreenCTM().a >= 14 &&
                        el.left>=frame.left && el.right<=frame.right;
                })"""), f"Unusable diagram or SQL at width {width}"

        # 3. Simulated-data disclosure, 3-project matrix & 12 Q&A accordions
        full_text = page.locator("body").inner_text()
        assert ("模拟" in full_text or "SIMULATED" in full_text.upper()) and "20261228" in full_text
        assert "study-rag" in full_text and "evalqa-harness" in full_text

        # Toggle 3min + EN pitch
        page.locator("[data-pitch-dur='3min']").click()
        page.locator("[data-pitch-lang='en']").click()
        page.wait_for_timeout(200)
        assert page.locator("[data-pitch-block='3min'] [data-lang='en']:not(.is-hidden)").count() == 1

        # Verify 12 interview Q&A items and toggle filter + accordion open
        assert page.locator("details.qa-item").count() == 12
        page.locator("details.qa-item summary").first.click()
        page.wait_for_timeout(200)
        assert page.locator("details.qa-item").first.evaluate("el => el.open") is True

        # Re-check zero horizontal overflow AFTER expanding interactive sections
        metrics_after = page.evaluate(
            """() => ({
                scrollWidth: document.documentElement.scrollWidth,
                clientWidth: document.documentElement.clientWidth
            })"""
        )
        assert metrics_after["scrollWidth"] <= metrics_after["clientWidth"], (
            f"Mobile horizontal overflow after expanding interactive section: {metrics_after}"
        )

        browser.close()

    assert external_requests == [], (
        f"External requests found in offline architecture.html: {external_requests}"
    )
    assert console_errors == [], f"Console errors in architecture.html: {console_errors}"
    assert page_errors == [], f"Page errors in architecture.html: {page_errors}"


def test_coverage_missing_signals_and_complete_evidence(live_server_url):
    with sync_playwright() as p:
        browser = launch_browser(p)
        page = browser.new_page()
        page.set_default_timeout(6000)
        page.goto(live_server_url, wait_until="networkidle")
        page.locator("#filter-date-start").fill("2026-09-30")
        page.locator("#filter-date-end").fill("2026-10-29")
        page.wait_for_function("() => document.querySelector('#kpi-dt-val').innerText.includes('7,252')")
        assert "不足" in page.locator("#kpi-dt-delta").inner_text()
        page.locator("#filter-date-start").fill("2026-09-29")
        page.locator("#filter-date-end").fill("2026-09-29")
        page.locator("#filter-line").select_option("L-SZ-02")
        page.locator("#filter-shift").select_option("DAY")
        page.wait_for_function("() => document.querySelector('#kpi-oee-val').innerText==='89.3%'")
        assert "样本不足" in page.locator("#kpi-alerts-badge").inner_text()
        assert "正常" not in page.locator(".btn-diagnose").first.inner_text()
        page.locator("#tab-agent").click()
        page.locator("#btn-clear-context").click()
        page.locator("#agent-input").fill("无锡近30天哪台设备 MTTR 最高？")
        page.locator("#btn-agent-send").click()
        first = page.locator("#inspector-panel-trace .trace-step").first
        first.locator("summary").click()
        assert first.locator("tbody tr").count() == 9
        assert "mttr_min" in first.inner_text() and "14.30" in first.inner_text()
        assert "18.01" in first.locator("tr").filter(has_text="EQ-WX03-RF1").inner_text()
        # An older answer's SQL#1 must reopen its own evidence after another turn.
        page.locator("#agent-input").fill("全厂近30天报废成本是多少？")
        page.locator("#btn-agent-send").click()
        page.locator(".msg-summary").filter(has_text="637,603.00").wait_for()
        assert "query_kpi_summary" in first.inner_text()
        old_answer = page.locator(".msg-summary").filter(has_text="EQ-WX01-PN1")
        assert old_answer.count() == 1
        old_answer.locator(".cite-token--sql").click()
        assert first.locator("details[open]").count() == 1
        assert "rank_equipment_reliability" in first.inner_text()
        assert "18.01" in first.locator("tr").filter(has_text="EQ-WX03-RF1").inner_text()
        browser.close()


def test_wuxi_shift_preset_shows_both_shifts_and_their_evidence(live_server_url: str) -> None:
    """The dashboard shortcut must submit a supported question, not a scope refusal."""
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            page = browser.new_page()
            page.goto(live_server_url, wait_until="networkidle")
            page.locator("#tab-agent").click()
            with page.expect_response("**/api/agent/ask") as response:
                page.get_by_role("button", name="L-WX-01 白夜班断层分析", exact=True).click()
            assert response.value.ok
            answer = response.value.json()
            assert answer["status"] == "completed", answer["sections"]["summary"]
            trace = answer["steps"][0]
            assert trace["tool_name"] == "detect_line_anomalies"
            assert trace["arguments"]["recent_start"] == "2026-12-07"
            assert trace["arguments"]["date_end"] == "2026-12-27"
            assert trace["arguments"]["line_id"] == "L-WX-01"
            assert trace["arguments"].get("shift_code") is None
            row, = trace["preview_rows"]
            assert row["recent_day_oee"] > row["recent_night_oee"]
            assert row["shift_gap_pp"] == pytest.approx(
                (row["recent_day_oee"] - row["recent_night_oee"]) * 100, abs=0.02
            )
            gap = f"白班减夜班 {row['shift_gap_pp']:+.2f} pp"
            page.locator("#agent-messages").get_by_text(gap, exact=False).first.wait_for()
        finally:
            browser.close()
