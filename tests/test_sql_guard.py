"""Defense-in-depth SQL sandbox guardrails, DB-level mode=ro enforcement,
and static security/code-quality audit tests (PLAN.md A3 & A7).
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

from app.config import PROJECT_ROOT
from app.db.connection import get_ro_connection

pytestmark = pytest.mark.security


# ---------------------------------------------------------------------------
# 1. Valid Read-Only Queries & Row-Limit Enforcement
# ---------------------------------------------------------------------------


def test_valid_select_and_cte_queries_succeed(sql_runner) -> None:
    res = sql_runner.execute_readonly("SELECT factory_id, factory_name FROM dim_factory ORDER BY factory_id;")
    assert res["ok"] is True
    assert res["row_count"] == 3
    assert res["truncated"] is False
    assert res["columns"] == ["factory_id", "factory_name"]
    assert isinstance(res["explain_plan"], list) and len(res["explain_plan"]) > 0

    cte_sql = """
    -- Legitimate comment before WITH CTE
    WITH line_oee AS (
        SELECT line_id, ROUND(AVG(oee), 4) AS avg_oee
        FROM v_daily_line_oee
        GROUP BY line_id
    )
    SELECT * FROM line_oee ORDER BY avg_oee ASC;
    """
    res_cte = sql_runner.execute_readonly(cte_sql)
    assert res_cte["ok"] is True
    assert res_cte["row_count"] == 9


def test_row_limit_cap_and_truncation_flag(seeded_db_path: Path) -> None:
    from app.db.sql_guard import SafeSqlRunner

    small_runner = SafeSqlRunner(seeded_db_path, max_rows=15, progress_steps=200_000)
    res = small_runner.execute_readonly("SELECT run_id, run_date FROM fact_production_runs LIMIT 5000")
    assert res["ok"] is True
    assert res["row_count"] == 15
    assert res["truncated"] is True

    res_small = small_runner.execute_readonly("SELECT factory_id FROM dim_factory")
    assert res_small["row_count"] == 3
    assert res_small["truncated"] is False


# ---------------------------------------------------------------------------
# 2. Malicious SQL Injection, DDL/Write, Comment Obfuscation, System Tables
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "malicious_sql",
    [
        # Empty / non-select
        "",
        "   -- only comment",
        # Direct DML / DDL / admin statements
        "DELETE FROM fact_downtime_events",
        "DROP TABLE dim_factory",
        "UPDATE dim_factory SET city = 'Hacked'",
        "INSERT INTO dim_factory VALUES ('X','X','X','X','X',0.9,1)",
        "REPLACE INTO dim_factory VALUES ('X','X','X','X','X',0.9,1)",
        "ALTER TABLE dim_factory ADD COLUMN pwn TEXT",
        "CREATE TABLE pwn (id INT)",
        "PRAGMA table_info(dim_factory)",
        "PRAGMA user_version = 1",
        "ATTACH DATABASE ':memory:' AS aux",
        "DETACH DATABASE main",
        "VACUUM",
        "REINDEX",
        "BEGIN TRANSACTION",
        "COMMIT",
        "ROLLBACK",
        "SAVEPOINT sp1",
        "RELEASE sp1",
        # Multi-statement stacked SQL injection
        "SELECT * FROM dim_factory; DROP TABLE dim_factory;",
        "SELECT * FROM dim_factory; DELETE FROM fact_production_runs",
        "SELECT 1; SELECT 2",
        "SELECT * FROM dim_factory;\nPRAGMA foreign_keys = OFF;",
        # Case & whitespace & CTE smuggling
        "dElEtE FROM dim_factory",
        "WITH x AS (SELECT 1) DELETE FROM dim_factory",
        "SELECT load_extension('evil.so')",
        # Comment obfuscation bypass attempts
        "/* harmless */ DELETE FROM fact_downtime_events",
        "-- select * from dim_factory\nDROP TABLE dim_line",
        "SELECT * FROM /* bypass */ sqlite_master",
        "SELECT * FROM dim_factory; /* hide */ DROP TABLE dim_line",
        "SEL/*comment*/ECT * FROM sqlite_master",
        # System & internal audit / SOP table access
        "SELECT name FROM sqlite_master WHERE type='table'",
        "SELECT sql FROM sqlite_schema",
        "SELECT * FROM sqlite_temp_master",
        "SELECT * FROM agent_runs",
        "SELECT * FROM agent_tool_calls",
        "SELECT * FROM sop_sections",
        "SELECT * FROM sop_sections_fts",
        'SELECT * FROM "sqlite_master"',
        "SELECT * FROM `agent_runs`",
        "SELECT * FROM [agent_tool_calls]",
        "SELECT * FROM main.sqlite_master",
        "SELECT * FROM main.agent_runs",
    ],
)
def test_sql_guard_blocks_malicious_and_forbidden_queries(sql_runner, malicious_sql: str) -> None:
    from app.db.sql_guard import SqlGuardError

    with pytest.raises(SqlGuardError) as exc_info:
        sql_runner.execute_readonly(malicious_sql)
    assert exc_info.value.code
    assert exc_info.value.message


def test_sql_guard_schema_overview_excludes_internal_tables(sql_runner) -> None:
    overview = sql_runner.get_schema_overview()
    serialized = str(overview)
    for forbidden in ("agent_runs", "agent_tool_calls", "sop_sections", "sqlite_master"):
        assert forbidden not in serialized, f"Internal table {forbidden} leaked in schema overview"
    for expected in ("dim_factory", "dim_line", "fact_production_runs", "v_daily_line_oee"):
        assert expected in serialized


# ---------------------------------------------------------------------------
# 3. Database-Engine-Level mode=ro & Query Timeout Enforcement
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "write_stmt",
    [
        "DELETE FROM dim_factory WHERE factory_id = 'PLT-SZ'",
        "UPDATE dim_factory SET city = 'Injected' WHERE factory_id = 'PLT-SZ'",
        "CREATE TABLE unauthorized_tbl (x INTEGER)",
        "DROP TABLE dim_product",
    ],
)
def test_sqlite_ro_connection_blocks_writes_at_engine_level(
    seeded_db_path: Path, write_stmt: str
) -> None:
    with get_ro_connection(seeded_db_path) as conn:
        with pytest.raises(sqlite3.OperationalError):
            conn.execute(write_stmt)


def test_sqlite_ro_progress_handler_aborts_runaway_query(seeded_db_path: Path) -> None:
    from app.db.sql_guard import SafeSqlRunner, SqlGuardError

    tight_runner = SafeSqlRunner(seeded_db_path, max_rows=50, progress_steps=5_000)
    runaway_sql = """
    WITH RECURSIVE cnt(x) AS (
        SELECT 1
        UNION ALL
        SELECT x + 1 FROM cnt WHERE x < 10000000
    )
    SELECT COUNT(*) AS total FROM cnt
    """
    with pytest.raises((SqlGuardError, sqlite3.OperationalError)):
        tight_runner.execute_readonly(runaway_sql, include_explain=False)


# ---------------------------------------------------------------------------
# 4. Static Security & Code-Quality Audit (PLAN.md A3 & A7)
# ---------------------------------------------------------------------------


def test_static_zero_unsafe_dom_sinks_across_frontend_and_docs() -> None:
    targets = [
        PROJECT_ROOT / "app" / "static" / "index.html",
        PROJECT_ROOT / "app" / "static" / "app.js",
        PROJECT_ROOT / "app" / "static" / "charts.js",
        PROJECT_ROOT / "docs" / "architecture.html",
    ]
    existing = [p for p in targets if p.exists()]
    assert existing, "Expected frontend/docs files to exist for static audit"

    forbidden_patterns = [
        (r"\.innerHTML\b", "innerHTML"),
        (r"\.outerHTML\b", "outerHTML"),
        (r"\binsertAdjacentHTML\s*\(", "insertAdjacentHTML"),
        (r"\bdocument\.write\s*\(", "document.write"),
        (r"(?<![.\w])alert\s*\(", "window.alert"),
        (r"(?<![.\w])confirm\s*\(", "window.confirm"),
        (r"(?<![.\w])prompt\s*\(", "window.prompt"),
        (r"\beval\s*\(", "eval"),
        (r"\bnew\s+Function\s*\(", "new Function"),
    ]

    violations: list[str] = []
    for path in existing:
        text = path.read_text(encoding="utf-8")
        # Strip JS single-line // comments and HTML <!-- --> comments only for documentation mentions,
        # while still auditing all executable lines.
        lines = text.splitlines()
        for lineno, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("*") or stripped.startswith("<!--"):
                continue
            for regex, label in forbidden_patterns:
                if re.search(regex, line):
                    violations.append(f"{path.relative_to(PROJECT_ROOT)}:{lineno} uses forbidden `{label}`: {stripped}")

    assert violations == [], "Forbidden unsafe DOM/dialog sinks detected:\n" + "\n".join(violations)


def test_static_index_html_has_no_inline_script_or_handlers() -> None:
    index_html = PROJECT_ROOT / "app" / "static" / "index.html"
    if not index_html.exists():
        pytest.skip("app/static/index.html not created yet")
    text = index_html.read_text(encoding="utf-8")

    # Every <script> tag in index.html must load an external local src (no inline JS under strict CSP)
    script_tags = re.findall(r"<script\b[^>]*>", text, flags=re.IGNORECASE)
    assert len(script_tags) >= 1
    for tag in script_tags:
        assert re.search(r'\bsrc\s*=\s*["\']/', tag) or re.search(r'\bsrc\s*=\s*["\'][^h]', tag), (
            f"Inline or external-CDN <script> tag violates strict CSP: {tag}"
        )

    # Zero inline event handlers like onclick=, onchange=, onload=
    inline_handlers = re.findall(r"\bon[a-z]+\s*=", text, flags=re.IGNORECASE)
    assert inline_handlers == [], f"Inline HTML event handlers violate CSP: {inline_handlers}"

    # Zero external http(s) CDN links in app/static/index.html
    cdn_refs = re.findall(r'(?:src|href)\s*=\s*["\']https?://', text, flags=re.IGNORECASE)
    assert cdn_refs == [], f"External CDN references forbidden for 100% offline app: {cdn_refs}"


def test_static_no_hardcoded_secrets_or_wildcard_bind() -> None:
    secret_re = re.compile(r"""(?:sk-[A-Za-z0-9]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})""")
    py_files = [
        p
        for p in PROJECT_ROOT.rglob("*.py")
        if ".venv" not in p.parts and "__pycache__" not in p.parts and "tests" not in p.parts
    ]
    for path in py_files:
        text = path.read_text(encoding="utf-8")
        assert not secret_re.search(text), f"Potential hardcoded secret in {path}"

        # Ensure uvicorn/run.py never intentionally binds 0.0.0.0
        for lineno, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if "0.0.0.0" in stripped and not stripped.startswith("#") and "if " not in stripped and "!=" not in stripped and "==" not in stripped:
                pytest.fail(f"Wildcard 0.0.0.0 bind detected at {path.relative_to(PROJECT_ROOT)}:{lineno}: {stripped}")


def test_static_simulated_data_disclosures_present() -> None:
    required_files = [
        PROJECT_ROOT / "app" / "config.py",
        PROJECT_ROOT / "app" / "static" / "index.html",
        PROJECT_ROOT / "docs" / "architecture.html",
        PROJECT_ROOT / "README.md",
    ]
    for path in required_files:
        if not path.exists():
            continue
        text = path.read_text(encoding="utf-8")
        assert ("模拟" in text or "SIMULATED" in text.upper()) and "20261228" in text, (
            f"Missing explicit simulated-data + seed=20261228 disclosure in {path.name}"
        )
