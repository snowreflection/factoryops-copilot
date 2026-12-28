"""Automated Playwright screenshot capture for FactoryOps Copilot demo assets.

Generates 5 crisp, reproducible screenshots under `docs/screenshots/` (and optionally
copies them into an artifact mirror folder for visual review):
  1. 01_bi_dashboard.png           (1440x900 Power BI overview + 4 native SVG charts)
  2. 02_crossfilter_sql_drawer.png (1440x900 Cross-filtered L-SZ-02 + View-SQL drawer)
  3. 03_agent_copilot_trace.png    (1440x900 Agent Copilot answer + multi-step Tool Trace)
  4. 04_sql_sandbox.png            (1440x900 Read-only SQL Explorer + EXPLAIN QUERY PLAN)
  5. 05_architecture_mobile.png    (390x844 Mobile responsive docs/architecture.html)
"""

from __future__ import annotations

import argparse
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import httpx
from playwright.sync_api import sync_playwright
from scripts.browser import launch_browser


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _start_local_server(db_path: Path) -> tuple[subprocess.Popen[str], str]:
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["FACTORYOPS_DB_PATH"] = str(db_path)
    env["FACTORYOPS_HOST"] = "127.0.0.1"
    env["FACTORYOPS_PORT"] = str(port)
    # Empty values prevent dotenv from restoring a developer's live credentials.
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        env[key] = ""

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 25.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=5)
            raise RuntimeError(f"uvicorn exited early:\n{out}\n{err}")
        try:
            if httpx.get(f"{base_url}/health", timeout=1.5).status_code == 200:
                return proc, base_url
        except httpx.HTTPError:
            time.sleep(0.25)

    proc.terminate()
    raise RuntimeError("Timed out waiting for FactoryOps Copilot server to start.")


def capture_all(output_dir: Path, mirror_dir: Path | None = None) -> list[Path]:
    output_dir.mkdir(parents=True, exist_ok=True)
    if mirror_dir is not None:
        mirror_dir.mkdir(parents=True, exist_ok=True)

    saved: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="factoryops_shots_") as tmpdir:
        db_path = Path(tmpdir) / "screenshots.db"
        proc, base_url = _start_local_server(db_path)
        try:
            with sync_playwright() as p:
                browser = launch_browser(p)

                # --- Desktop 1440x900 captures ---
                d_ctx = browser.new_context(
                    viewport={"width": 1440, "height": 900},
                    device_scale_factor=1.5,
                )
                page = d_ctx.new_page()
                page.goto(base_url, wait_until="networkidle")
                page.wait_for_selector("#chart-shift-heatmap svg", timeout=10000)
                page.wait_for_function(
                    "() => !document.getElementById('kpi-oee-val').textContent.includes('--')",
                    timeout=10000,
                )
                page.wait_for_timeout(600)

                # 1. BI Dashboard overview (full dashboard with KPIs, 4 SVGs & anomaly table)
                p1 = output_dir / "01_bi_dashboard.png"
                page.screenshot(path=str(p1), full_page=True)
                saved.append(p1)

                # 2. Cross-filter L-SZ-02 + Open View-SQL slide-over drawer (viewport capture)
                page.locator("#preset-14d").click()
                page.wait_for_timeout(500)
                page.locator("#chart-line-ranking svg g[data-line-id='L-SZ-02']").click()
                page.wait_for_timeout(600)
                page.locator("button[data-sql-id='downtime_pareto']").click()
                page.wait_for_selector("#sql-drawer:not(.is-hidden)", timeout=5000)
                page.wait_for_timeout(450)

                p2 = output_dir / "02_crossfilter_sql_drawer.png"
                page.screenshot(path=str(p2), full_page=False)
                saved.append(p2)

                page.locator("#btn-close-sql-drawer").click()
                page.wait_for_selector("#sql-drawer", state="hidden", timeout=5000)
                page.locator("#btn-reset-filters").click()
                page.wait_for_timeout(400)

                # 3. Agent Copilot with visible multi-step Tool Trace & [SQL#]/[SOP#] citations
                page.locator("#tab-agent").click()
                page.wait_for_selector("#view-agent.is-active", timeout=5000)
                page.locator("#agent-input").fill(
                    "苏州 SMT-2号线 (L-SZ-02) 近 14 天 OEE 为什么骤降？请给出数据依据和 SOP 处置步骤。"
                )
                page.locator("#btn-agent-send").click()
                page.wait_for_function(
                    "() => document.querySelectorAll('#inspector-panel-trace .trace-step').length >= 3",
                    timeout=15000,
                )
                page.wait_for_timeout(500)

                p3 = output_dir / "03_agent_copilot_trace.png"
                page.screenshot(path=str(p3), full_page=False)
                saved.append(p3)

                # 4. SQL Sandbox with window-function query & EXPLAIN QUERY PLAN
                page.locator("#tab-sql").click()
                page.wait_for_selector("#view-sql.is-active", timeout=5000)
                page.wait_for_selector("#sql-schema-tree .schema-details", timeout=5000)
                page.locator("#sql-editor").fill(
                    "WITH daily AS (\n"
                    "    SELECT run_date, SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes) AS oee,\n"
                    "           ROUND(SUM(downtime_minutes), 1) AS dt_min\n"
                    "    FROM fact_production_runs WHERE line_id = 'L-SZ-02' AND run_date >= '2026-12-14' GROUP BY run_date\n"
                    ")\n"
                    "SELECT run_date, ROUND(oee, 4) AS oee,\n"
                    "       ROUND(AVG(oee) OVER (ORDER BY julianday(run_date) RANGE BETWEEN 6 PRECEDING AND CURRENT ROW), 4) AS oee_ma7, dt_min\n"
                    "FROM daily ORDER BY run_date DESC;"
                )
                page.locator("#sql-editor").evaluate("el => { el.scrollTop = 0; }")
                page.locator("#btn-sql-run").click()
                page.wait_for_selector("#sql-explain-card:not(.is-hidden)", timeout=10000)
                page.wait_for_function(
                    "() => document.getElementById('sql-result-table').innerText.includes('2026-12-27')",
                    timeout=10000,
                )
                page.wait_for_timeout(450)

                p4 = output_dir / "04_sql_sandbox.png"
                page.screenshot(path=str(p4), full_page=False)
                saved.append(p4)
                d_ctx.close()

                # --- Mobile 390x844 capture of docs/architecture.html ---
                arch_file = PROJECT_ROOT / "docs" / "architecture.html"
                if arch_file.exists():
                    m_ctx = browser.new_context(
                        viewport={"width": 390, "height": 844},
                        device_scale_factor=2.0,
                    )
                    mpage = m_ctx.new_page()
                    mpage.goto(arch_file.resolve().as_uri(), wait_until="load")
                    mpage.wait_for_timeout(500)
                    p5 = output_dir / "05_architecture_mobile.png"
                    # Capture crisp top-to-diagram mobile viewport (scroll height ~1900px shows Hero + Section 1 + SVG 1)
                    mpage.screenshot(path=str(p5), full_page=False)
                    saved.append(p5)
                    m_ctx.close()

                browser.close()
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()

    if mirror_dir is not None:
        for src in saved:
            shutil.copy2(src, mirror_dir / src.name)

    return saved


def main() -> None:
    parser = argparse.ArgumentParser(description="Capture FactoryOps Copilot UI screenshots.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=PROJECT_ROOT / "docs" / "screenshots",
        help="Destination folder for PNG screenshots.",
    )
    parser.add_argument(
        "--mirror-dir",
        type=Path,
        default=None,
        help="Optional secondary directory to mirror captured screenshots.",
    )
    args = parser.parse_args()
    paths = capture_all(args.output_dir, args.mirror_dir)
    for path in paths:
        print(f"Captured: {path} ({path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
