"""Standardized OpenAI-compatible ToolRegistry shared by offline & LLM planners.

Every tool operates strictly read-only:
- 5 BI tools execute whitelisted parameterized `.sql` files via `QueryCatalog`.
- 1 KB tool searches SQLite FTS5 SOP sections via `search_sop`.
- 1 SQL sandbox tool executes user/LLM ad-hoc SQL through `SafeSqlRunner`.
"""

from __future__ import annotations

import time
from typing import Any

from app.config import Settings
from app.db.query_catalog import QueryCatalog
from app.db.sql_guard import SafeSqlRunner, SqlGuardError
from app.kb.sop_index import search_sop


class ToolRegistry:
    """Centralized registry, OpenAI JSON schemas, and safe dispatcher for Agent tools."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.catalog = QueryCatalog(settings.db_path, settings.sql_dir)
        self.sql_runner = SafeSqlRunner(
            settings.db_path,
            max_rows=settings.sql_max_rows,
            progress_steps=settings.sql_timeout_steps,
        )
        self._tool_specs: list[dict[str, Any]] = self._build_tool_specs()
        self._spec_by_name: dict[str, dict[str, Any]] = {spec["name"]: spec for spec in self._tool_specs}

    def _build_tool_specs(self) -> list[dict[str, Any]]:
        specs = [
            {
                "name": "query_kpi_summary",
                "zh_title": "查询核心制造 KPI 总览",
                "zh_description": "按日期与工厂/产线/班次/产品切片汇总加权 OEE(A×P×Q)、FPY、非计划停机、MTBF/MTTR 及环比。",
                "kind": "sql",
                "sql_id": "kpi_overview",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "query_kpi_summary",
                        "description": (
                            "Query weighted manufacturing KPI summary (OEE = Availability * Performance * Quality, "
                            "FPY, unplanned downtime, MTBF, MTTR) with period-over-period comparison."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "date_start": {
                                    "type": "string",
                                    "description": "Inclusive start date YYYY-MM-DD",
                                },
                                "date_end": {
                                    "type": "string",
                                    "description": "Inclusive end date YYYY-MM-DD",
                                },
                                "factory_id": {
                                    "type": "string",
                                    "description": "Optional factory ID: PLT-SZ, PLT-WX, PLT-CD",
                                },
                                "line_id": {
                                    "type": "string",
                                    "description": "Optional line ID e.g. L-SZ-02, L-WX-01, L-CD-03",
                                },
                                "shift_code": {
                                    "type": "string",
                                    "enum": ["DAY", "NIGHT"],
                                    "description": "Optional shift filter",
                                },
                                "product_id": {"type": "string", "description": "Optional product ID"},
                            },
                            "required": [],
                        },
                    },
                },
            },
            {
                "name": "detect_line_anomalies",
                "zh_title": "检测产线 OEE / 班次断层 / 高 MTTR 异常",
                "zh_description": "将近 N 天表现与历史基线对比，识别 OEE 骤降、白夜班断层与高 MTTR 设备预警及首要停机原因。",
                "kind": "sql",
                "sql_id": "anomaly_detection",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "detect_line_anomalies",
                        "description": (
                            "Detect abnormal lines by comparing recent N days against historical baseline: "
                            "identifies OEE sudden drop, day-vs-night shift gap, high MTTR breakdowns, and top downtime cause."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "recent_days": {
                                    "type": "integer",
                                    "default": 14,
                                    "description": "Length of recent comparison window in days (default 14, range 1-90)",
                                },
                                "factory_id": {"type": "string", "description": "Optional factory filter"},
                                "line_id": {"type": "string", "description": "Optional line filter"},
                                "date_end": {"type": "string", "description": "Optional end date YYYY-MM-DD"},
                            },
                            "required": [],
                        },
                    },
                },
            },
            {
                "name": "analyze_downtime_pareto",
                "zh_title": "停机原因 80/20 帕累托分析",
                "zh_description": "按停机时长降序计算各故障原因占比、累计占比、平均停机时长及首要贡献设备。",
                "kind": "sql",
                "sql_id": "downtime_pareto",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "analyze_downtime_pareto",
                        "description": (
                            "Run 80/20 Pareto downtime analysis ordered by total downtime minutes, "
                            "returning event count, share_pct, cumulative_pct, avg_duration_min, and top_equipment_id."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "date_start": {"type": "string", "description": "Start date YYYY-MM-DD"},
                                "date_end": {"type": "string", "description": "End date YYYY-MM-DD"},
                                "factory_id": {"type": "string"},
                                "line_id": {"type": "string"},
                                "shift_code": {"type": "string", "enum": ["DAY", "NIGHT"]},
                                "product_id": {"type": "string"},
                                "include_planned": {
                                    "type": "boolean",
                                    "default": False,
                                    "description": "Include planned changeover downtime if true; default false",
                                },
                            },
                            "required": [],
                        },
                    },
                },
            },
            {
                "name": "analyze_quality_defects",
                "zh_title": "质检缺陷拆解与报废成本分析",
                "zh_description": "统计缺陷代码分布、检出工站（SPI/AOI/FCT）、累计占比、报废成本与首要关联设备。",
                "kind": "sql",
                "sql_id": "quality_defects_breakdown",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "analyze_quality_defects",
                        "description": (
                            "Break down quality defects by defect code, detection station (SPI/AOI/FCT), "
                            "scrap cost, cumulative share, and top contributing equipment."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "date_start": {"type": "string", "description": "Start date YYYY-MM-DD"},
                                "date_end": {"type": "string", "description": "End date YYYY-MM-DD"},
                                "factory_id": {"type": "string"},
                                "line_id": {"type": "string"},
                                "shift_code": {"type": "string", "enum": ["DAY", "NIGHT"]},
                                "product_id": {"type": "string"},
                            },
                            "required": [],
                        },
                    },
                },
            },
            {
                "name": "search_sop_kb",
                "zh_title": "检索维修与工艺 SOP 知识库 (FTS5)",
                "zh_description": "基于中英双语 FTS5 BM25 检索 8 份本地模拟工厂标准作业指导书，提供排障与指标口径依据。",
                "kind": "sop",
                "sql_id": None,
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "search_sop_kb",
                        "description": (
                            "Search local simulated manufacturing SOP knowledge base using bilingual CJK+English FTS5 BM25 "
                            "to retrieve standard troubleshooting procedures, safety checks, and KPI definitions."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "query": {
                                    "type": "string",
                                    "description": "Search keywords combining fault codes (e.g. THERMAL_DRIFT, FEEDER_JAM) and Chinese terms",
                                },
                                "top_k": {
                                    "type": "integer",
                                    "default": 3,
                                    "description": "Maximum SOP sections to return (1-8)",
                                },
                                "category": {
                                    "type": "string",
                                    "description": "Optional SOP category filter: Process, Equipment, Quality, Operations, Governance",
                                },
                            },
                            "required": ["query"],
                        },
                    },
                },
            },
            {
                "name": "run_safe_readonly_sql",
                "zh_title": "执行只读 SQL 沙箱查询",
                "zh_description": "在白名单表/视图、词法校验与 SQLite mode=ro 双重护栏下执行自定义 SELECT/WITH 查询。",
                "kind": "sql",
                "sql_id": "custom_readonly_sql",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "run_safe_readonly_sql",
                        "description": (
                            "Execute a validated read-only SELECT or WITH query against allowlisted star-schema tables/views "
                            "(dim_*, fact_*, v_*) under strict read-only SQLite sandbox protection."
                        ),
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "sql": {
                                    "type": "string",
                                    "description": "Read-only SELECT or WITH SQL query",
                                },
                            },
                            "required": ["sql"],
                        },
                    },
                },
            },
        ]

        common = specs[0]["openai_schema"]["function"]["parameters"]
        specs[1]["openai_schema"]["function"]["parameters"]["properties"].update(common["properties"])
        name = "rank_equipment_reliability"
        specs.append(
            {
                "name": name,
                "kind": "sql",
                "sql_id": "equipment_reliability",
                "zh_title": "设备维修时长排名",
                "zh_description": "按设备排名，区分故障修复和全部非计划停机。",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": name,
                        "parameters": {
                            **common,
                            "properties": {**common["properties"], "equipment_id": {"type": "string"}},
                        },
                        "description": "Rank machines by Equipment repair MTTR and separately by all unplanned stops.",
                    },
                },
            }
        )
        specs.append(
            {
                "name": "lookup_event",
                "kind": "sql",
                "sql_id": "drilldown_events",
                "zh_title": "工单核对",
                "zh_description": "按事件编号核对单条停机工单。",
                "openai_schema": {
                    "type": "function",
                    "function": {
                        "name": "lookup_event",
                        "description": "Look up one downtime event in scope.",
                        "parameters": {
                            "type": "object",
                            "properties": {**common["properties"], "event_id": {"type": "string"}},
                            "required": ["event_id"],
                        },
                    },
                },
            }
        )
        return specs

    def list_tools(self) -> list[dict[str, Any]]:
        """Return full tool metadata + OpenAI JSON Schema for UI & API inspection."""
        return [dict(spec) for spec in self._tool_specs]

    def openai_tools_schema(self) -> list[dict[str, Any]]:
        """Return strictly OpenAI-compatible `tools` array for chat completions."""
        return [spec["openai_schema"] for spec in self._tool_specs]

    def execute(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Dispatch a single tool call strictly by registered name and capture latency/rows."""
        args = dict(arguments or {})
        spec = self._spec_by_name.get(tool_name)
        if spec is None:
            return {
                "ok": False,
                "tool_name": tool_name,
                "arguments": args,
                "kind": "sql",
                "sql_id": None,
                "title": "未知工具",
                "sql": None,
                "rows": [],
                "row_count": 0,
                "latency_ms": 0.0,
                "error_code": "UNKNOWN_TOOL",
                "error": f"未注册的工具名称：{tool_name}",
            }

        t0 = time.perf_counter()
        try:
            if spec["kind"] == "sql" and tool_name != "run_safe_readonly_sql":
                if tool_name == "lookup_event":
                    if not args.get("event_id"):
                        raise ValueError("缺少事件编号")
                    args["limit"] = 1
                res = self.catalog.run_named_query(spec["sql_id"], args, include_explain=False)
                return self._ok_sql_result(tool_name, res)

            if tool_name == "search_sop_kb":
                query_text = str(args.get("query", "")).strip()
                top_k = int(args.get("top_k", 3) or 3)
                category = args.get("category")
                # FTS orders candidates. Operational guidance must also match an observed code.
                required = set(args.get("required_tags") or [])
                hits = search_sop(
                    self.settings.db_path,
                    query=query_text,
                    top_k=12 if required else top_k,
                    category=category,
                )
                if required:
                    hits = [
                        h for h in hits if required.intersection(t.strip() for t in h["tags"].split(","))
                    ][:top_k]
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "arguments": {
                        "query": query_text,
                        "top_k": top_k,
                        "category": category,
                        "required_tags": sorted(required),
                    },
                    "kind": "sop",
                    "sql_id": None,
                    "title": f"SOP 知识库检索：{query_text}",
                    "sql": None,
                    "rows": hits,
                    "row_count": len(hits),
                    "latency_ms": round(elapsed_ms, 2),
                    "error_code": None,
                    "error": None,
                }

            if tool_name == "run_safe_readonly_sql":
                raw_sql = str(args.get("sql", ""))
                res = self.sql_runner.execute_readonly(raw_sql, include_explain=True)
                return {
                    "ok": True,
                    "tool_name": tool_name,
                    "arguments": {"sql": res["sql"]},
                    "kind": "sql",
                    "sql_id": "custom_readonly_sql",
                    "title": "只读 SQL 沙箱查询",
                    "sql": res["sql"],
                    "rows": res["rows"],
                    "row_count": res["row_count"],
                    "latency_ms": res["latency_ms"],
                    "explain_plan": res["explain_plan"],
                    "truncated": res["truncated"],
                    "error_code": None,
                    "error": None,
                }

        except SqlGuardError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "ok": False,
                "tool_name": tool_name,
                "arguments": args,
                "kind": spec["kind"],
                "sql_id": spec["sql_id"],
                "title": spec["zh_title"],
                "sql": None,
                "rows": [],
                "row_count": 0,
                "latency_ms": round(elapsed_ms, 2),
                "error_code": exc.code,
                "error": exc.message,
            }
        except Exception as exc:  # pragma: no cover - defensive fallback
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return {
                "ok": False,
                "tool_name": tool_name,
                "arguments": args,
                "kind": spec["kind"],
                "sql_id": spec["sql_id"],
                "title": spec["zh_title"],
                "sql": None,
                "rows": [],
                "row_count": 0,
                "latency_ms": round(elapsed_ms, 2),
                "error_code": "TOOL_EXECUTION_ERROR",
                "error": str(exc),
            }

        raise AssertionError(f"Unhandled tool dispatch: {tool_name}")

    @staticmethod
    def _ok_sql_result(tool_name: str, res: dict[str, Any]) -> dict[str, Any]:
        return {
            "ok": True,
            "tool_name": tool_name,
            "arguments": res["params"],
            "kind": "sql",
            "sql_id": res["query_id"],
            "title": res["title"],
            "sql": res["sql"],
            "rows": res["rows"],
            "row_count": res["row_count"],
            "latency_ms": res["latency_ms"],
            "error_code": None,
            "error": None,
        }
