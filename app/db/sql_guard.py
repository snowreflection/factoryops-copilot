"""Read-only SQL sandbox with defense-in-depth lexical, allowlist, and engine guardrails.

Defense layers enforced in order:
1. Length & comment stripping (prevents `SEL/**/ECT` or `--` comment obfuscation).
2. Single-statement check (rejects internal semicolons outside string literals).
3. Forbidden write/DDL/admin keyword denylist (INSERT/UPDATE/DELETE/DROP/PRAGMA/ATTACH/...).
4. Mandatory `SELECT` or `WITH` statement prefix.
5. System & internal table denylist (`sqlite_*`, `pragma_*`, `agent_*`, `sop_sections*`)
   PLUS strict FROM/JOIN table allowlist (only the 10 analytical tables/views + query CTEs).
6. Outer `SELECT * FROM (<sql>) AS _sandbox_q LIMIT :max_rows` row cap.
7. SQLite URI `?mode=ro` + `PRAGMA query_only = ON` + VM step-count progress abort.
"""

from __future__ import annotations

import re
import sqlite3
import time
from pathlib import Path
from typing import Any

from app.db.connection import get_ro_connection

# Explicit allowlist of analytical star-schema tables & read-only views.
ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "dim_factory",
        "dim_line",
        "dim_equipment",
        "dim_product",
        "fact_production_runs",
        "fact_downtime_events",
        "fact_quality_defects",
        "v_daily_line_oee",
        "v_downtime_detail",
        "v_quality_detail",
    }
)

TABLE_DESCRIPTIONS: dict[str, tuple[str, str]] = {
    "dim_factory": ("table", "维度表：模拟工厂（苏州/无锡/成都，含 is_simulated=1 标记）"),
    "dim_line": ("table", "维度表：9 条 SMT 与精密装联产线及其 OEE/FPY 目标"),
    "dim_equipment": ("table", "维度表：27 台关键设备（贴片机/回流焊/AOI/六轴机械臂）"),
    "dim_product": ("table", "维度表：6 类电子产品与标准成本/理想节拍"),
    "fact_production_runs": ("table", "事实表：90 天 × 9 线 × 2 班次生产运行汇总（1,620 行）"),
    "fact_downtime_events": ("table", "事实表：停机故障与换线事件明细（含原因码与工单号）"),
    "fact_quality_defects": ("table", "事实表：质检缺陷数量、检出工站与报废成本明细"),
    "v_daily_line_oee": ("view", "只读宽表视图：班次粒度 OEE / A / P / Q 与维度属性"),
    "v_downtime_detail": ("view", "只读宽表视图：停机明细关联工厂、产线与设备"),
    "v_quality_detail": ("view", "只读宽表视图：质量缺陷明细关联设备与产品"),
}

# Write, DDL, transaction, and administrative keywords blocked everywhere outside strings.
FORBIDDEN_KEYWORDS: frozenset[str] = frozenset(
    {
        "INSERT",
        "UPDATE",
        "DELETE",
        "DROP",
        "ALTER",
        "CREATE",
        "REPLACE",
        "ATTACH",
        "DETACH",
        "PRAGMA",
        "VACUUM",
        "REINDEX",
        "TRIGGER",
        "LOAD_EXTENSION",
        "SAVEPOINT",
        "RELEASE",
        "BEGIN",
        "COMMIT",
        "ROLLBACK",
        "EXPLAIN",
        "ANALYZE",
        "TRUNCATE",
        "GRANT",
        "REVOKE",
    }
)

# System catalogs and internal SOP/audit tables never exposed to the SQL sandbox.
FORBIDDEN_TABLES: frozenset[str] = frozenset(
    {
        "sqlite_master",
        "sqlite_schema",
        "sqlite_temp_master",
        "sqlite_temp_schema",
        "sqlite_sequence",
        "sqlite_stat1",
        "sqlite_stat4",
        "agent_runs",
        "agent_tool_calls",
        "sop_sections",
        "sop_sections_fts",
    }
)

FORBIDDEN_TABLE_PREFIXES: tuple[str, ...] = (
    "sqlite_",
    "pragma_",
    "sop_sections",
    "agent_",
)

MAX_SQL_LENGTH = 8_000

# Token regex applied to comment-stripped, string-redacted SQL.
_TOKEN_RE = re.compile(
    r'"(?:""|[^"])*"'          # double-quoted identifier
    r"|`(?:``|[^`])*`"         # backtick-quoted identifier
    r"|\[[^\]]*\]"             # bracket-quoted identifier
    r"|[A-Za-z_][A-Za-z0-9_]*" # bare identifier / keyword
    r"|[(),.;]"                # structural punctuation
)

# Clauses that immediately terminate a FROM/JOIN table list.
_CLAUSE_STOP_WORDS: frozenset[str] = frozenset(
    {
        "WHERE",
        "GROUP",
        "ORDER",
        "HAVING",
        "LIMIT",
        "OFFSET",
        "UNION",
        "INTERSECT",
        "EXCEPT",
        "WINDOW",
        "ON",
        "USING",
        "JOIN",
        "INNER",
        "LEFT",
        "RIGHT",
        "FULL",
        "CROSS",
        "NATURAL",
        "SET",
        "VALUES",
    }
)

# Curated sample queries for the SQL Explorer UI (7 analytical + 1 intentional guardrail demo).
SAMPLE_QUERIES: list[dict[str, Any]] = [
    {
        "id": "weighted_oee_by_factory",
        "title": "各工厂加权 OEE 守恒验证 (A × P × Q)",
        "category": "OEE建模",
        "description": "使用分子分母先求和再做比率的方式计算各工厂加权 OEE，避免算术平均失真。",
        "is_guardrail_demo": False,
        "sql": (
            "SELECT\n"
            "    factory_id,\n"
            "    factory_name,\n"
            "    COUNT(*) AS shifts,\n"
            "    SUM(operating_minutes) / SUM(planned_minutes) AS availability,\n"
            "    SUM(ideal_cycle_sec * total_units / 60.0) / SUM(operating_minutes) AS performance,\n"
            "    SUM(ideal_cycle_sec * good_units) / SUM(ideal_cycle_sec * total_units) AS quality_oee,\n"
            "    CAST(SUM(good_units) AS REAL) / SUM(total_units) AS quality_fpy,\n"
            "    SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes) AS weighted_oee\n"
            "FROM v_daily_line_oee\n"
            "GROUP BY factory_id, factory_name\n"
            "ORDER BY weighted_oee DESC;"
        ),
    },
    {
        "id": "sz02_recent_vs_baseline",
        "title": "苏州 L-SZ-02 近 14 天 vs 历史基线对比",
        "category": "异常定位",
        "description": "使用条件聚合对比苏州 2 号线近 14 天与此前 76 天基线的 OEE 与 FPY 骤降幅度。",
        "is_guardrail_demo": False,
        "sql": (
            "SELECT\n"
            "    CASE WHEN run_date >= '2026-12-14' THEN '近14天(异常期)' ELSE '历史基线(前76天)' END AS period,\n"
            "    COUNT(*) AS shift_count,\n"
            "    ROUND(AVG(downtime_minutes), 1) AS avg_dt_per_shift,\n"
            "    ROUND(CAST(SUM(good_units) AS REAL) / SUM(total_units), 4) AS fpy,\n"
            "    ROUND(SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes), 4) AS oee\n"
            "FROM v_daily_line_oee\n"
            "WHERE line_id = 'L-SZ-02'\n"
            "GROUP BY period;"
        ),
    },
    {
        "id": "wx01_day_night_gap",
        "title": "无锡 L-WX-01 近 21 天白夜班断层分析",
        "category": "班次对比",
        "description": "比较无锡 1 号线近 21 天两班的 OEE、FPY 和班均停机时长。",
        "is_guardrail_demo": False,
        "sql": (
            "SELECT\n"
            "    shift_code,\n"
            "    COUNT(*) AS shifts,\n"
            "    ROUND(AVG(downtime_minutes), 1) AS avg_dt_min,\n"
            "    ROUND(SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes), 4) AS oee,\n"
            "    ROUND(CAST(SUM(good_units) AS REAL) / SUM(total_units), 4) AS fpy\n"
            "FROM v_daily_line_oee\n"
            "WHERE line_id = 'L-WX-01' AND run_date >= '2026-12-07'\n"
            "GROUP BY shift_code;"
        ),
    },
    {
        "id": "pareto_unplanned_downtime",
        "title": "非计划停机 80/20 帕累托窗口分析",
        "category": "窗口函数",
        "description": "使用 CTE + 累计窗口 SUM() OVER 识别造成 80% 停机损失的关键原因。",
        "is_guardrail_demo": False,
        "sql": (
            "WITH reason_totals AS (\n"
            "    SELECT reason_code, reason_label, COUNT(*) AS events, ROUND(SUM(duration_minutes), 1) AS total_min\n"
            "    FROM v_downtime_detail\n"
            "    WHERE is_planned = 0 AND event_date >= '2026-11-28'\n"
            "    GROUP BY reason_code, reason_label\n"
            ")\n"
            "SELECT\n"
            "    ROW_NUMBER() OVER (ORDER BY total_min DESC) AS rank_no,\n"
            "    reason_code, reason_label, events, total_min,\n"
            "    ROUND(SUM(total_min) OVER (ORDER BY total_min DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)\n"
            "          * 100.0 / SUM(total_min) OVER (), 2) AS cumulative_pct\n"
            "FROM reason_totals\n"
            "ORDER BY total_min DESC;"
        ),
    },
    {
        "id": "equipment_mttr_top10",
        "title": "设备故障 MTTR 排名 Top 10",
        "category": "设备可靠性",
        "description": "近 30 天非计划设备故障停机均时和样本量。",
        "is_guardrail_demo": False,
        "sql": (
            "SELECT\n"
            "    equipment_id, equipment_name, vendor, line_id,\n"
            "    COUNT(*) AS failure_count,\n"
            "    ROUND(SUM(duration_minutes), 1) AS total_dt_min,\n"
            "    AVG(duration_minutes) AS mttr_min\n"
            "FROM v_downtime_detail\n"
            "WHERE is_planned = 0 AND downtime_category = 'Equipment' AND event_date >= '2026-11-28'\n"
            "GROUP BY equipment_id, equipment_name, vendor, line_id\n"
            "ORDER BY mttr_min DESC, equipment_id\n"
            "LIMIT 10;"
        ),
    },
    {
        "id": "rolling_7d_oee_ma",
        "title": "近 30 天 OEE 每日走势与 7 日滚动均线",
        "category": "窗口函数",
        "description": "用自然日窗口计算平滑趋势，缺少昨日观测时不计算日环比。",
        "is_guardrail_demo": False,
        "sql": (
            "WITH daily AS (\n"
            "    SELECT run_date,\n"
            "           SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes) AS oee\n"
            "    FROM fact_production_runs\n"
            "    WHERE run_date >= '2026-11-28'\n"
            "    GROUP BY run_date\n"
            ")\n"
            "SELECT\n"
            "    run_date,\n"
            "    ROUND(oee, 4) AS oee,\n"
            "    ROUND(AVG(oee) OVER (ORDER BY julianday(run_date) RANGE BETWEEN 6 PRECEDING AND CURRENT ROW), 4) AS ma7,\n"
            "    ROUND((oee - MAX(oee) OVER (ORDER BY julianday(run_date) RANGE BETWEEN 1 PRECEDING AND 1 PRECEDING)) * 100.0, 2) AS dod_pp\n"
            "FROM daily\n"
            "ORDER BY run_date DESC;"
        ),
    },
    {
        "id": "scrap_cost_by_defect_product",
        "title": "近 30 天缺陷报废成本 Top 10（按缺陷 × 产品）",
        "category": "质量成本",
        "description": "量化各缺陷类型与产品组合的直接报废成本，辅助质量改善立项优先级排序。",
        "is_guardrail_demo": False,
        "sql": (
            "SELECT\n"
            "    defect_code, defect_label, product_name, detection_station,\n"
            "    SUM(defect_qty) AS total_defect_qty,\n"
            "    ROUND(SUM(scrap_cost), 2) AS total_scrap_cost\n"
            "FROM v_quality_detail\n"
            "WHERE defect_date >= '2026-11-28'\n"
            "GROUP BY defect_code, defect_label, product_name, detection_station\n"
            "ORDER BY total_scrap_cost DESC\n"
            "LIMIT 10;"
        ),
    },
    {
        "id": "guardrail_delete_demo",
        "title": "[安全拦截演示] 尝试执行 DELETE 写操作",
        "category": "安全护栏",
        "description": "演示纵深防御：词法守卫 + SQLite mode=ro 双重拦截任何写库/删库语句。",
        "is_guardrail_demo": True,
        "sql": "DELETE FROM fact_production_runs WHERE run_date < '2026-10-01';",
    },
]


class SqlGuardError(ValueError):
    """Raised whenever user SQL violates the read-only sandbox policy."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(message)


def _strip_comments_and_redact_strings(sql: str) -> tuple[str, str]:
    """Strip SQL comments while respecting quotes; also return a string-redacted copy.

    Why two outputs?
    - `cleaned_sql` keeps original single-quoted string values intact so it can be
      executed directly by SQLite after passing validation.
    - `code_only_sql` replaces single-quoted string contents with `''` so lexical
      checks for semicolons, write keywords, and table names never false-positive
      on harmless filter text, while still seeing all identifiers and quoted names.
    """
    cleaned_chars: list[str] = []
    code_chars: list[str] = []
    n = len(sql)
    i = 0

    while i < n:
        ch = sql[i]
        nxt = sql[i + 1] if i + 1 < n else ""

        # Single-line comment: -- ... \n (replace with single space to avoid token gluing)
        if ch == "-" and nxt == "-":
            i += 2
            while i < n and sql[i] != "\n":
                i += 1
            cleaned_chars.append(" ")
            code_chars.append(" ")
            continue

        # Multi-line block comment: /* ... */
        if ch == "/" and nxt == "*":
            end = sql.find("*/", i + 2)
            if end == -1:
                raise SqlGuardError("UNCLOSED_COMMENT", "SQL 包含未闭合的多行注释 /* ... */，已拦截。")
            i = end + 2
            cleaned_chars.append(" ")
            code_chars.append(" ")
            continue

        # Single-quoted string literal: '...' (with '' escape)
        if ch == "'":
            start = i
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlGuardError("UNCLOSED_LITERAL", "SQL 包含未闭合的字符串常量，已拦截。")
            cleaned_chars.append(sql[start:i])
            code_chars.append("''")
            continue

        # Double-quoted or backtick-quoted SQL identifier: preserve in both outputs
        if ch in ('"', "`"):
            quote_char = ch
            start = i
            i += 1
            closed = False
            while i < n:
                if sql[i] == quote_char:
                    if i + 1 < n and sql[i + 1] == quote_char:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise SqlGuardError("UNCLOSED_IDENTIFIER", "SQL 包含未闭合的引号标识符，已拦截。")
            ident = sql[start:i]
            cleaned_chars.append(ident)
            code_chars.append(ident)
            continue

        # Bracket-quoted SQLite identifier: [table_name]
        if ch == "[":
            end = sql.find("]", i + 1)
            if end == -1:
                raise SqlGuardError("UNCLOSED_IDENTIFIER", "SQL 包含未闭合的方括号标识符，已拦截。")
            ident = sql[i : end + 1]
            cleaned_chars.append(ident)
            code_chars.append(ident)
            i = end + 1
            continue

        cleaned_chars.append(ch)
        code_chars.append(ch)
        i += 1

    return "".join(cleaned_chars).strip(), "".join(code_chars).strip()


def _unquote_identifier(token: str) -> str:
    """Remove SQLite identifier quoting (`"`, `` ` ``, `[...]`) and normalize case."""
    if len(token) >= 2:
        if token[0] == '"' and token[-1] == '"':
            return token[1:-1].replace('""', '"').strip().lower()
        if token[0] == "`" and token[-1] == "`":
            return token[1:-1].replace("``", "`").strip().lower()
        if token[0] == "[" and token[-1] == "]":
            return token[1:-1].strip().lower()
    return token.strip().lower()


def _is_identifier_token(token: str) -> bool:
    """Return True if token represents a bare or quoted SQL identifier."""
    if not token:
        return False
    if token[0] in ('"', "`", "["):
        return True
    return token[0].isalpha() or token[0] == "_"


def _extract_cte_names(tokens: list[str]) -> set[str]:
    """Collect CTE names introduced by `WITH [RECURSIVE] name [(cols)] AS (...)`.

    Tracking CTE names lets our FROM/JOIN allowlist accept legitimate query-local
    CTEs while rejecting any reference to unauthorized physical tables.
    """
    cte_names: set[str] = set()
    n = len(tokens)
    i = 0
    while i < n:
        if tokens[i].upper() == "WITH":
            i += 1
            if i < n and tokens[i].upper() == "RECURSIVE":
                i += 1
            # Parse comma-separated CTE definitions at this WITH's parenthesis depth.
            while i < n:
                if not _is_identifier_token(tokens[i]):
                    break
                candidate_name = _unquote_identifier(tokens[i])
                i += 1
                # Skip optional CTE column list: cte_name(col1, col2)
                if i < n and tokens[i] == "(":
                    depth = 1
                    i += 1
                    while i < n and depth > 0:
                        if tokens[i] == "(":
                            depth += 1
                        elif tokens[i] == ")":
                            depth -= 1
                        i += 1
                if i >= n or tokens[i].upper() != "AS":
                    break
                cte_names.add(candidate_name)
                i += 1
                # Optional SQLite materialization hint: AS [NOT] MATERIALIZED (...)
                if i < n and tokens[i].upper() == "NOT":
                    i += 1
                if i < n and tokens[i].upper() == "MATERIALIZED":
                    i += 1
                # Skip over CTE body `(...)`
                if i < n and tokens[i] == "(":
                    depth = 1
                    i += 1
                    while i < n and depth > 0:
                        if tokens[i] == "(":
                            depth += 1
                        elif tokens[i] == ")":
                            depth -= 1
                        i += 1
                if i < n and tokens[i] == ",":
                    i += 1
                    continue
                break
        else:
            i += 1
    return cte_names


def _validate_referenced_tables(tokens: list[str], cte_names: set[str]) -> None:
    """Ensure every FROM / JOIN target is either a declared CTE or in ALLOWED_TABLES."""
    n = len(tokens)
    i = 0

    while i < n:
        upper = tokens[i].upper()
        if upper in ("FROM", "JOIN"):
            i += 1
            # Parse one target (or comma-separated targets after FROM).
            while i < n:
                tok = tokens[i]
                if tok == "(":
                    # Derived subquery; its internal FROM/JOIN clauses will be checked as we advance.
                    break
                if not _is_identifier_token(tok):
                    break

                # Handle optional schema qualifier like `main.dim_line`
                raw_name = _unquote_identifier(tok)
                if i + 2 < n and tokens[i + 1] == "." and _is_identifier_token(tokens[i + 2]):
                    schema_name = raw_name
                    if schema_name != "main":
                        raise SqlGuardError(
                            "FORBIDDEN_SCHEMA",
                            f"禁止跨 Schema 访问 `{schema_name}`，仅允许查询主分析模型。",
                        )
                    table_name = _unquote_identifier(tokens[i + 2])
                    i += 3
                else:
                    table_name = raw_name
                    i += 1

                if table_name in FORBIDDEN_TABLES or table_name.startswith(FORBIDDEN_TABLE_PREFIXES):
                    raise SqlGuardError(
                        "FORBIDDEN_TABLE",
                        f"禁止访问系统表或内部审计/知识库表 `{table_name}`。",
                    )

                if table_name not in ALLOWED_TABLES and table_name not in cte_names:
                    raise SqlGuardError(
                        "TABLE_NOT_ALLOWED",
                        f"表或视图 `{table_name}` 不在只读分析白名单内。允许范围：{', '.join(sorted(ALLOWED_TABLES))}",
                    )

                # For JOIN, only one target immediately follows JOIN.
                if upper == "JOIN":
                    break

                # For FROM, skip optional `[AS] alias` and inspect comma-separated joins.
                if i < n and tokens[i].upper() == "AS":
                    i += 2
                elif i < n and _is_identifier_token(tokens[i]) and tokens[i].upper() not in _CLAUSE_STOP_WORDS:
                    i += 1

                if i < n and tokens[i] == ",":
                    i += 1
                    continue
                break
        else:
            i += 1


def _authorize_read(action, table, column, database, source):
    """Enforce resolved SQLite object names independently of the lexical checks."""
    if action == sqlite3.SQLITE_READ:
        if database not in (None, "main") or (table or "").lower() not in ALLOWED_TABLES:
            return sqlite3.SQLITE_DENY
    elif action not in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class SafeSqlRunner:
    """Read-only analytical SQL executor with lexical guardrails and SQLite URI lock."""

    def __init__(
        self,
        db_path: Path,
        max_rows: int = 200,
        progress_steps: int = 200_000,
    ) -> None:
        self.db_path = Path(db_path)
        self.max_rows = max(1, min(int(max_rows), 1000))
        self.progress_steps = int(progress_steps)

    def validate_sql(self, sql: str) -> str:
        """Validate user SQL and return normalized comment-free single-statement SQL."""
        if not isinstance(sql, str) or not sql.strip():
            raise SqlGuardError("EMPTY_SQL", "SQL 语句不能为空。")
        if len(sql) > MAX_SQL_LENGTH:
            raise SqlGuardError("QUERY_TOO_LONG", f"SQL 长度超过上限（{MAX_SQL_LENGTH} 字符）。")

        cleaned, code_only = _strip_comments_and_redact_strings(sql)
        if not cleaned:
            raise SqlGuardError("EMPTY_SQL", "剥离注释后 SQL 为空，请提供有效的 SELECT 查询。")

        # Allow at most a single trailing semicolon; reject any embedded semicolon.
        if cleaned.endswith(";"):
            cleaned = cleaned[:-1].rstrip()
        if code_only.endswith(";"):
            code_only = code_only[:-1].rstrip()

        if ";" in code_only:
            raise SqlGuardError("MULTI_STATEMENT", "只读沙箱禁止多语句执行（检测到多余分号 `;`）。")

        tokens = _TOKEN_RE.findall(code_only)
        if not tokens:
            raise SqlGuardError("EMPTY_SQL", "未识别到有效的 SQL 词法单元。")

        # Scan all bare/quoted tokens for forbidden write/DDL/admin keywords & restricted tables.
        for tok in tokens:
            if not _is_identifier_token(tok):
                continue
            unquoted_lower = _unquote_identifier(tok)
            upper_bare = tok.upper() if tok[0] not in ('"', "`", "[") else unquoted_lower.upper()

            if upper_bare in FORBIDDEN_KEYWORDS:
                raise SqlGuardError(
                    "FORBIDDEN_KEYWORD",
                    f"只读沙箱拦截了危险关键词 `{upper_bare}`：禁止任何写入、DDL、事务或管理命令。",
                )
            if unquoted_lower in FORBIDDEN_TABLES or unquoted_lower.startswith(FORBIDDEN_TABLE_PREFIXES):
                raise SqlGuardError(
                    "FORBIDDEN_TABLE",
                    f"禁止访问系统元数据表或内部审计表 `{unquoted_lower}`。",
                )

        # Statement must start with SELECT or WITH.
        first_kw = tokens[0].upper()
        if first_kw not in ("SELECT", "WITH"):
            raise SqlGuardError(
                "READ_ONLY_REQUIRED",
                f"仅允许以 SELECT 或 WITH 开头的只读分析查询（当前开头为 `{tokens[0]}`）。",
            )

        # Enforce allowlist on every physical table/view referenced by FROM or JOIN.
        cte_names = _extract_cte_names(tokens)
        _validate_referenced_tables(tokens, cte_names)

        return cleaned

    def execute_readonly(self, sql: str, include_explain: bool = True) -> dict[str, Any]:
        """Validate and execute SQL inside a strict read-only SQLite sandbox."""
        cleaned = self.validate_sql(sql)
        wrapped_sql = f"SELECT * FROM (\n{cleaned}\n) AS _sandbox_q LIMIT ?"

        t0 = time.perf_counter()
        try:
            with get_ro_connection(self.db_path, progress_steps=self.progress_steps) as conn:
                conn.set_authorizer(_authorize_read)
                explain_plan: list[dict[str, Any]] = []
                if include_explain:
                    plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {cleaned}").fetchall()
                    explain_plan = [
                        {
                            "id": int(row["id"]),
                            "parent": int(row["parent"]),
                            "detail": str(row["detail"]),
                        }
                        for row in plan_rows
                    ]

                cursor = conn.execute(wrapped_sql, (self.max_rows + 1,))
                columns = [desc[0] for desc in (cursor.description or [])]
                raw_rows = cursor.fetchmany(self.max_rows + 1)
        except sqlite3.OperationalError as exc:
            err_msg = str(exc)
            if "interrupted" in err_msg.lower():
                raise SqlGuardError(
                    "QUERY_TIMEOUT",
                    "查询超出只读沙箱计算步数上限并被安全中止，请增加日期或产线过滤条件。",
                ) from exc
            if "readonly" in err_msg.lower() or "attempt to write" in err_msg.lower():
                raise SqlGuardError(
                    "READ_ONLY_DB",
                    "数据库引擎层只读保护（mode=ro + query_only=ON）已拦截写操作。",
                ) from exc
            raise SqlGuardError("SQL_EXECUTION_ERROR", f"SQL 执行失败：{err_msg}") from exc
        except sqlite3.DatabaseError as exc:
            raise SqlGuardError("SQL_EXECUTION_ERROR", f"SQL 语法或数据库错误：{exc}") from exc

        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        truncated = len(raw_rows) > self.max_rows
        limited_rows = [dict(row) for row in raw_rows[: self.max_rows]]

        return {
            "ok": True,
            "sql": cleaned,
            "columns": columns,
            "rows": limited_rows,
            "row_count": len(limited_rows),
            "truncated": truncated,
            "latency_ms": round(elapsed_ms, 2),
            "explain_plan": explain_plan,
        }

    def get_schema_overview(self) -> dict[str, Any]:
        """Return schema metadata (columns, PKs, row counts) for allowlisted tables/views."""
        tables: list[dict[str, Any]] = []
        views: list[dict[str, Any]] = []

        # Order dimensions -> facts -> views for intuitive BI explorer presentation.
        ordered_names = [
            "dim_factory",
            "dim_line",
            "dim_equipment",
            "dim_product",
            "fact_production_runs",
            "fact_downtime_events",
            "fact_quality_defects",
            "v_daily_line_oee",
            "v_downtime_detail",
            "v_quality_detail",
        ]

        with get_ro_connection(self.db_path) as conn:
            for name in ordered_names:
                kind, desc = TABLE_DESCRIPTIONS[name]
                # Safe because `name` comes strictly from the hardcoded `ordered_names` allowlist.
                col_rows = conn.execute(f"PRAGMA table_info({name})").fetchall()
                row_count = int(conn.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0])
                item = {
                    "name": name,
                    "kind": kind,
                    "description": desc,
                    "row_count": row_count,
                    "columns": [
                        {
                            "name": str(c["name"]),
                            "type": str(c["type"] or "TEXT"),
                            "notnull": bool(c["notnull"]),
                            "pk": bool(c["pk"]),
                        }
                        for c in col_rows
                    ],
                }
                if kind == "table":
                    tables.append(item)
                else:
                    views.append(item)

        return {
            "tables": tables,
            "views": views,
            "allowed_tables": ordered_names,
            "max_rows": self.max_rows,
            "sample_queries": SAMPLE_QUERIES,
        }
