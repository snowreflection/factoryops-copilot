# FactoryOps Copilot — 项目方案、接口契约与对齐验收清单 (`PLAN.md`)

> **定位**：面向外企制造数字化、数据工程与 AI 应用岗（捷普 / 埃森哲 / ABB / 凯捷等）的开源求职展示项目，精准补齐现有作品集（`study-rag`、`evalqa-harness`）之外的三块核心能力证据：**SQL 数据分析建模**、**Power BI 风格离线交互看板**、**多工具协同 Agent 排障与安全护栏**。
>
> **数据真实性声明（必须贯穿前端、README 与架构文档）**：本系统全部工厂、产线、设备、工单、停机、良率及维修 SOP 均为本地确定性种子（`seed=20261228`）生成的模拟数据，仅用于制造数字化工程演示与自动化测试，不冒充任何真实企业业务。

---

## 1. 验收标准与「草稿 → 对齐复盘 → 改进」执行机制

### 四条硬性验收标准
1. **一键跑通、测试全过**：按 `README.md` 步骤创建环境、运行 `python run.py`（或初始化脚本 + uvicorn）即可离线启动；`pytest` 全部通过（含数据/SQL、安全护栏、API、Agent 工具路由与护栏、Playwright 端到端测试）。
2. **模拟数据明示**：前端顶部常驻横幅、`README.md` 开头、`docs/architecture.html`、数据库 `dim_factory.is_simulated=1` 均明示为模拟数据，绝不冒充真实生产业务。
3. **手机可读架构 HTML，面试追问能接住**：`docs/architecture.html` 为单文件 100% 离线响应式页面（390px 手机端零横向溢出 + 桌面端舒适阅读），讲清数据流、星型模型、模块职责、SQL 剖析、关键工程取舍、与 `study-rag` / `evalqa-harness` 的差异定位、30 秒 & 3 分钟中英双语口述稿、外企高频追问 12 题。
4. **代码无黑魔法、复杂逻辑有注释**：零前端构建框架、零外部 CDN、零隐式魔法元编程；星型聚合口径、窗口函数、SQL 护栏、CJK FTS5 分词、SVG 坐标映射、Agent 多步规划逻辑均配有清晰注释。

### 迭代对齐机制（Anti-Premature-Done）
- **每个模块首次完成一律视为「Draft v1」**，禁止直接宣布完成。
- 必须由独立审计员 (`qa-verifier`) 按本文第 8 节「逐项对齐与改进审查表」进行**实跑 + 代码审查 + 界面截图视觉检查**，主动挖掘改进空间（体验、边界条件、SQL 准确性、安全细节、文档说服力），形成具体的改进意见回传作者。
- 作者完成 **Draft v2 修订**并经审计员复验 100% 对齐与测试全绿后，方可视为交付完成。

---

## 2. 业务场景与模拟数据设计（已落地 `app/db/schema.sql` & `seed_data.py`）

### 2.1 星型数据模型（Star Schema）
- **4 张维度表**：`dim_factory`（3 个模拟工厂：苏州/无锡/成都）、`dim_line`（9 条 SMT/组装产线）、`dim_equipment`（27 台关键设备：贴片机/回流焊/AOI/机械臂伺服单元）、`dim_product`（6 类电子产品）。
- **3 张事实表**（90 天 `2026-09-29` ~ `2026-12-27` × 9 线 × 2 班次 = 1,620 班次记录，数千条停机与缺陷记录）：
  - `fact_production_runs`：计划时间、停机时间、运行时间、理想节拍、总产出、良品、报废、返工、换线时间。
  - `fact_downtime_events`：停机原因、分类、是否计划内、持续分钟数、故障设备、工单号。
  - `fact_quality_defects`：缺陷代码、数量、报废成本、检出工站（SPI/AOI/FCT）、关联设备。
- **3 个只读宽表视图**：`v_daily_line_oee`、`v_downtime_detail`、`v_quality_detail`。
- **知识库与审计表**：`sop_sections` + `sop_sections_fts`（SQLite FTS5）、`agent_runs`、`agent_tool_calls`。
- **核心数学守恒口径（SEMI E10 / ISO 22400）**：
  - 加权可用率 `Availability = SUM(operating_minutes) / SUM(planned_minutes)`
  - 加权性能率 `Performance = SUM(ideal_cycle_sec * total_units / 60.0) / SUM(operating_minutes)`
  - 加权良品率 `Quality (FPY) = SUM(good_units) / SUM(total_units)`
  - 加权 `OEE = SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes)`，严格满足 `OEE = Availability × Performance × Quality`（任意切片聚合均成立）。

### 2.2 三个可复现的埋点运营异常
1. **异常 1（苏州厂 `L-SZ-02` 近 14 天）**：回流焊炉 `EQ-SZ02-RF1` 频繁 `THERMAL_DRIFT` 报警，引发 `SOLDER_VOID` / `COLD_SOLDER` 激增，OEE 较基线骤降 > 10pp（对应 `SOP-01`）。
2. **异常 2（无锡厂 `L-WX-01` 近 21 天夜班）**：高速贴片机 `EQ-WX01-PN1` 频繁 `FEEDER_JAM` 短停与 `MISSING_COMPONENT` 抛料，导致显著的白夜班 OEE 断层（对应 `SOP-02` & `SOP-06`）。
3. **异常 3（成都厂 `L-CD-03` 近 30 天）**：机械臂伺服单元 `EQ-CD03-RB1` 发生高耗时 `SERVO_ALARM` 停机，单次维修时长拉高全线 MTTR（对应 `SOP-05`）。

---

## 3. SQL 分析层与安全只读沙箱契约

### 3.1 独立命名 SQL 分析库（已建 `app/sql/*.sql`）
| Query ID | 文件 | 核心 SQL 技法 |
|---|---|---|
| `kpi_overview` | `app/sql/kpi_overview.sql` | 多表 JOIN + CTE + 条件聚合 + 当期/上期加权 OEE/FPY/MTBF/MTTR 环比 |
| `oee_daily_trend` | `app/sql/oee_daily_trend.sql` | CTE + 窗口函数 `AVG() OVER (ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)` + `LAG(..., 1)` + `LAG(..., 7)` |
| `line_ranking` | `app/sql/line_ranking.sql` | 4 表 JOIN + CTE + `DENSE_RANK()` + `RANK() OVER (PARTITION BY factory_id)` + `AVG() OVER (PARTITION BY factory_id)` + 白夜班条件聚合 |
| `downtime_pareto` | `app/sql/downtime_pareto.sql` | 4 表 JOIN + CTE + `ROW_NUMBER()` + 累计窗口 `SUM() OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` 实现 80/20 帕累托 |
| `shift_defect_heatmap` | `app/sql/shift_defect_heatmap.sql` | 多表 JOIN + 班次聚合 + 窗口占比 `SUM() OVER (PARTITION BY line_id)` + 各班次 Top 缺陷 |
| `anomaly_detection` | `app/sql/anomaly_detection.sql` | 多 CTE + 基线 vs 近期对比 + 异常分级 + `RANK() OVER` 预警排序 |
| `quality_defects_breakdown` | `app/sql/quality_defects_breakdown.sql` | 多表 JOIN + 累计窗口占比 + 报废成本与关联首要设备 |
| `drilldown_events` | `app/sql/drilldown_events.sql` | 5 表 JOIN + 全维度交叉筛选参数 + 排序分页 |

### 3.2 `app/db/query_catalog.py` 公开接口契约
- `class QueryCatalog(db_path: Path, sql_dir: Path)`:
  - `list_queries() -> list[dict]`：返回所有命名查询的 `query_id`, `title`, `techniques`, `sql` 源码。
  - `get_sql(query_id: str) -> dict`：按白名单 ID 返回元信息与完整 `.sql` 源码（防路径遍历）。
  - `run_named_query(query_id: str, params: dict) -> dict`：通过 `get_ro_connection` 执行参数化查询，返回 `{"query_id", "title", "sql", "rows", "row_count", "latency_ms", "explain_plan"}`。

### 3.3 `app/db/sql_guard.py` 公开接口契约（纵深防御）
- `class SafeSqlRunner(db_path: Path, max_rows: int = 200, progress_steps: int = 200_000)`:
  - **允许表/视图白名单**：`dim_factory`, `dim_line`, `dim_equipment`, `dim_product`, `fact_production_runs`, `fact_downtime_events`, `fact_quality_defects`, `v_daily_line_oee`, `v_downtime_detail`, `v_quality_detail`。
  - **护栏规则**：
    1. 剥离单行/多行注释后再做词法检查（防注释绕过）。
    2. 禁止分号多语句（仅允许末尾单个可选分号）。
    3. 必须以 `SELECT` 或 `WITH` 开头。
    4. 禁止任何写/DDL/管理关键词（`INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `REPLACE`, `ATTACH`, `DETACH`, `PRAGMA`, `VACUUM`, `REINDEX`, `TRIGGER`, `LOAD_EXTENSION`, `SAVEPOINT`, `RELEASE`, `BEGIN`, `COMMIT`, `ROLLBACK`）。
    5. 禁止访问系统表与内部审计表（`sqlite_master`, `sqlite_schema`, `sqlite_temp_master`, `agent_runs`, `agent_tool_calls`, `sop_sections`, `sop_sections_fts`）。
    6. 外层包 `SELECT * FROM (<user_sql>) AS _sandbox_q LIMIT :_max_rows` 强制行数上限（或检测 `LIMIT` 上限）。
    7. 连接层使用 `get_ro_connection(db_path, progress_steps=...)`（`?mode=ro` + `PRAGMA query_only=ON` + VM 步数超时中断）。
  - `validate_sql(sql: str) -> str`：合法则返回规范化 SQL，非法抛出 `SqlGuardError(code, message)`。
  - `execute_readonly(sql: str, include_explain: bool = True) -> dict`：返回 `{"ok": True, "sql": cleaned, "columns": [...], "rows": [...], "row_count": int, "truncated": bool, "latency_ms": float, "explain_plan": [...]}`。
  - `get_schema_overview() -> dict`：返回白名单表/视图的列结构、主键、样本行数与预设示例查询列表。

---

## 4. 维修与工艺 SOP 知识库契约 (`app/kb/`)

### 4.1 8 份本地模拟 SOP 文档 (`app/kb/docs/SOP-01..08.md`)
每份 Markdown 带清晰元信息头（`doc_id`, `title`, `category`, `tags`，并注明「模拟工厂标准作业指导书」），按 `## ` 章节切分：
1. `SOP-01_reflow_oven_thermal_drift.md` — 回流焊温区漂移、焊锡空洞与冷焊排查（对应 `THERMAL_DRIFT` / `SOLDER_VOID` / `COLD_SOLDER`）
2. `SOP-02_smt_feeder_jam_pickup_error.md` — 高速贴片机供料器卡料与抛料/缺件排查（对应 `FEEDER_JAM` / `MISSING_COMPONENT`）
3. `SOP-03_aoi_false_call_calibration.md` — AOI 误报停线复判与光源相机标定（对应 `AOI_FALSE_CALL` / `SHIFT_MISALIGN`）
4. `SOP-04_solder_paste_spi_bridging.md` — 锡膏印刷桥连/偏位与钢网清洗规范（对应 `SPI_PASTE_CLEAN` / `SOLDER_BRIDGE`）
5. `SOP-05_robotic_conveyor_servo_alarm.md` — 六轴机械臂/伺服传送报警与高 MTTR 快速复位（对应 `SERVO_ALARM`）
6. `SOP-06_shift_handover_oee_recovery.md` — 白夜班交接与夜班 OEE 衰减专项治理
7. `SOP-07_oee_fpy_mttr_kpi_definitions.md` — 制造数字化核心指标口径（OEE / FPY / MTBF / MTTR / 帕累托）
8. `SOP-08_changeover_smed_standard.md` — SMED 快速换线与首件确认标准作业（对应 `CHANGEOVER` / `MATERIAL_WAIT`）

### 4.2 `app/kb/sop_index.py` 公开接口契约
- **纯 stdlib 中英混合分词器**：将连续中文切分为 2-gram 词元（如 `回流焊温区` -> `回流 流焊 焊温 温区`）并与英文/数字词元（如 `oee`, `mttr`, `feeder_jam`, `l-sz-02`）空格拼接存入 FTS5 `search_tokens` 列，无需外部 NLP 包即可支持精准中文+英文术语 BM25 检索。
- `index_sop_documents(db_path: Path, sop_dir: Path) -> int`：幂等重建 `sop_sections` 与 `sop_sections_fts`。
- `search_sop(db_path: Path, query: str, top_k: int = 4, category: str | None = None) -> list[dict]`：返回 `[{"section_id", "doc_id", "doc_title", "section_title", "category", "tags", "snippet", "content", "score", "source_file"}]`。
- `list_sops(db_path: Path) -> list[dict]`：返回全部 SOP 文档及章节目录供前端浏览。

---

## 5. 双引擎多工具 Agent 契约 (`app/agent/`)

### 5.1 6 个标准化工具（OpenAI-compatible JSON Schema，`app/agent/tools.py`）
1. `query_kpi_summary(date_start, date_end, factory_id?, line_id?, shift_code?, product_id?)` → 执行 `kpi_overview.sql`
2. `detect_line_anomalies(recent_days=14, factory_id?, line_id?)` → 执行 `anomaly_detection.sql`
3. `analyze_downtime_pareto(date_start, date_end, factory_id?, line_id?, shift_code?, include_planned=False)` → 执行 `downtime_pareto.sql`
4. `analyze_quality_defects(date_start, date_end, factory_id?, line_id?, shift_code?)` → 执行 `quality_defects_breakdown.sql`
5. `search_sop_kb(query, top_k=3, category?)` → 检索 `sop_sections_fts`
6. `run_safe_readonly_sql(sql)` → 调用 `SafeSqlRunner.execute_readonly`，供 LLM 或离线自定义 SQL 问答路径使用

### 5.2 统一编排器与双引擎契约 (`app/agent/orchestrator.py`)
- `class AgentOrchestrator(settings: Settings)`:
  - `list_tools() -> list[dict]`：返回 6 个工具的 OpenAI Function Calling JSON Schema 与中文用途说明。
  - `ask(question: str, context_filters: dict | None = None, preferred_engine: str = "auto") -> dict`：
    - **安全与范围护栏（引擎之前执行）**：
      - 检测写库/删库/SQL 注入意图（如 `DELETE`、`DROP`、`UPDATE`、`清空表`、`修改数据库`）→ `status="refused"`，返回明确只读策略说明并落库审计。
      - 检测与制造运营/KPI/设备/质量/SOP/SQL 完全无关的闲聊或域外问题（如天气、股票、写诗、翻译小说）→ `status="refused"`，礼貌说明能力边界并给出可提问示例，不胡编数据。
    - **默认引擎 `offline_react`**（零 API 密钥、100% 确定性多步 ReAct）：
      - Step 1 实体与意图解析：自动抽取工厂（苏州/`PLT-SZ`、无锡/`PLT-WX`、成都/`PLT-CD`）、产线（`L-SZ-02`、苏州2号线等）、班次（白班/夜班）、时间窗（近7天/14天/30天/90天）以及问题类型（异常根因排障、停机帕累托、班次对比、KPI总览、缺陷质量、MTTR/设备故障、纯 SOP/指标口径、自定义 SQL）。
      - Step 2 多步工具链调用（典型排障触发 3~4 步）：例如「苏州 B2/SMT-2号线 OEE 为什么下降」自动依次调用 `detect_line_anomalies` → `analyze_downtime_pareto` → `analyze_quality_defects` → `search_sop_kb`（根据查出的 Top 原因 `THERMAL_DRIFT` 动态构造 SOP 查询词，而非硬编码死答案！）。
      - Step 3 证据编号与结构化回答合成：每个数据库工具结果赋予 `[SQL#1]`, `[SQL#2]`，每条 SOP 命中赋予 `[SOP#1]`, `[SOP#2]`；输出包含：**结论摘要**、**关键数据依据（带 `[SQL#N]`）**、**根因与处置建议（带 `[SOP#N]`）**、**推荐追问**。
    - **可选引擎 `llm_function_calling`** (`planner_llm.py`)：
      - 当 `.env` 配置了 `LLM_API_KEY` + `LLM_BASE_URL` + `LLM_MODEL` 且请求未强制 `offline` 时，通过 `httpx` 调用 OpenAI-compatible `/chat/completions`（带 `tools=[...]`），最多 5 轮 `tool_calls` 循环驱动**完全同一套 `ToolRegistry`**；超时或网络异常时自动优雅降级至 `offline_react` 并在响应中明示 `fallback_reason`。
    - **审计持久化**：每次问答完整写入 `agent_runs` 与 `agent_tool_calls`，返回：
      ```json
      {
        "trace_id": "TRC-...",
        "engine_mode": "offline_react",
        "status": "completed",
        "question": "...",
        "answer": "...",
        "sections": {"summary": "...", "findings": [...], "actions": [...]},
        "steps": [
          {
            "step_no": 1,
            "thought": "...",
            "tool_name": "detect_line_anomalies",
            "arguments": {},
            "evidence_id": "SQL#1",
            "sql_id": "anomaly_detection",
            "row_count": 9,
            "latency_ms": 3.2,
            "ok": true,
            "preview_rows": [...]
          }
        ],
        "citations": [
          {"id": "SQL#1", "kind": "sql", "title": "...", "detail": "..."},
          {"id": "SOP#1", "kind": "sop", "doc_id": "SOP-01", "title": "...", "snippet": "..."}
        ],
        "followups": ["..."],
        "total_latency_ms": 18.4,
        "disclaimer": "..."
      }
      ```

---

## 6. FastAPI 后端与安全契约 (`app/api/` & `app/main.py`)

### 6.1 REST API 清单
- `GET /health` → 健康状态、数据日期范围、总记录数、LLM 是否启用、模拟数据声明
- `GET /api/bi/filters` → 所有可选工厂、产线、产品、班次、日期范围及预设快捷时段（近14天/近30天/全90天）
- `GET /api/bi/overview` → `kpi_overview.sql`（支持 `date_start`, `date_end`, `factory_id`, `line_id`, `shift_code`, `product_id`）
- `GET /api/bi/trend` → `oee_daily_trend.sql`
- `GET /api/bi/lines` → `line_ranking.sql`
- `GET /api/bi/pareto` → `downtime_pareto.sql`（含 `include_planned`）
- `GET /api/bi/heatmap` → `shift_defect_heatmap.sql`
- `GET /api/bi/anomalies` → `anomaly_detection.sql`（含 `recent_days`）
- `GET /api/bi/defects` → `quality_defects_breakdown.sql`
- `GET /api/bi/drilldown` → `drilldown_events.sql`（支持交叉筛选 `reason_code` 与 `limit`）
- `GET /api/bi/export.csv` → 导出当前筛选条件下的明细 CSV（防 CSV 公式注入：对 `= + - @` 开头字段加单引号转义；`Content-Disposition: attachment`）
- `GET /api/bi/sql-catalog` & `GET /api/bi/sql-catalog/{query_id}` → 返回看板底层 `.sql` 源码与技法标注
- `GET /api/sql/schema` → 返回白名单表结构与推荐练习 SQL
- `POST /api/sql/execute` → 只读 SQL 沙箱执行（返回结果集 + `EXPLAIN QUERY PLAN`）
- `POST /api/agent/ask` → 调用 `AgentOrchestrator.ask`
- `GET /api/agent/tools` → 返回 Agent 工具清单与 JSON Schema
- `GET /api/agent/history` → 返回近期 `agent_runs` 及每条的工具步数与耗时
- `GET /api/agent/sops` → 返回 8 份 SOP 文档结构

### 6.2 强制安全规范（遵循 `mandatory-secure-web-skills`）
- **HTTP 安全头**：
  - `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; object-src 'none'; frame-ancestors 'none'; base-uri 'self'`（零 `'unsafe-inline'`！）
  - `X-Content-Type-Options: nosniff`
  - `X-Frame-Options: DENY`
  - `Permissions-Policy: camera=(), microphone=(), geolocation=()`
  - `/api/*` 响应加 `Cache-Control: no-store`
  - 每请求注入 `X-Request-ID`
- **最小权限与限流**：
  - 所有分析查询仅走 `mode=ro` 只读连接。
  - 内置轻量 IP 滑动窗口限流中间件（默认 600 req/min，防止本地滥用并体现生产工程意识）。
  - 严格绑定 `127.0.0.1`（禁止 `0.0.0.0`）；不配置宽泛 CORS `*`。
  - 错误响应不泄露 Python Traceback 或本地绝对路径。
  - 在 `app/main.py` 明确注释 `# TODO(security)` 说明本项目作为本地离线单机求职演示未启用多租户 OAuth2/RBAC 与 HTTPS 终止，生产部署时需接入企业 SSO 与反向代理 TLS。

---

## 7. 离线 Power BI 前端与手机架构 HTML 契约

### 7.1 主应用 (`app/static/index.html`, `styles.css`, `charts.js`, `app.js`)
- **视觉与布局**：外企制造数字化 Power BI 专业风格（浅灰画布 `#F3F5F8` + 洁白卡片 + 深石板蓝顶栏 `#0F172A` + 工业蓝 `#0284C7` / 预警琥珀 `#D97706` / 故障红 `#DC2626` / 达标绿 `#059669`）。
- **常驻模拟数据明示条**：顶部明确展示 `SIMULATED DATA · seed=20261228 · 90天模拟工厂数据（非真实业务）`。
- **三大主视图切换**：
  1. **运营分析看板 (Power BI Dashboard)**：
     - 全局切片器栏（日期快捷切换 14D/30D/90D + 自定义日期 + 工厂 + 产线 + 班次 + 产品 + 重置筛选 + 活跃交叉筛选标签 Chips + CSV 导出）。
     - 5 张 KPI 卡片（OEE + 拆解 A×P×Q、良品率 FPY、非计划停机时长、MTTR / MTBF、异常产线预警数），带环比红绿 Delta 徽标。
     - **4 个零依赖纯原生 SVG 交互图表**（每张卡片右上角均有「查看 SQL」按钮打开底层 `.sql` 源码抽屉）：
       1. OEE 每日趋势 + 7 日滚动均线双线图（含目标线 85% 与悬停 Tooltip）
       2. 产线 OEE 排行条形图（点击任一产线条触发全页**交叉筛选 Cross-filtering**，再次点击取消！）
       3. 停机原因 80/20 帕累托柱折组合图（左轴停机分钟柱、右轴累计占比红/琥珀折线 + 80% 参考线；点击原因柱交叉筛选下方明细表！）
       4. 产线 × 班次 OEE 矩阵热力图（直观暴露 `L-WX-01` 夜班断层，点击单元格交叉筛选！）
     - 底部可切换下钻明细表（停机工单明细 / 异常检测预警列表 / 缺陷成本拆解），支持一键点「让 Agent 诊断此异常」直接带上下文跳转 Agent 视图！
  2. **AI 排障助手 (Agent Copilot)**：
     - 左侧：对话问答区 + 6 个一键典型面试演示提问（覆盖异常根因排障、白夜班对比、MTTR 高停机、KPI 口径、SOP 排查、SQL 写操作拦截演示）。
     - 右侧：实时可视化 **Tool Trace 执行轨迹面板**（逐 step 展示 `thought`、工具名、入参 JSON、耗时 ms、命中行数、`[SQL#N]` 数据预览表与 `[SOP#N]` 规程依据卡片）+ 近期审计历史列表。
  3. **只读 SQL 实验室 (SQL Explorer)**：
     - 左侧：星型模型表与视图字段树 + 8 个内置面试精选 SQL 模板一键载入（含 1 个故意触发安全拦截的 `DELETE` 演示按钮）。
     - 右侧：SQL 编辑器、执行按钮、状态与耗时栏、`EXPLAIN QUERY PLAN` 索引命中可视化面板、结果表格与只读护栏提示。
- **前端安全铁律**：全站 JS 严格零 `innerHTML` / `outerHTML` / `insertAdjacentHTML` / `document.write` / `alert` / `confirm` / `prompt`！所有 HTML 与 SVG 节点均通过 `document.createElement` / `document.createElementNS` + `textContent` 构建。

### 7.2 手机可读架构说明 HTML (`docs/architecture.html`)
- 单文件 100% 离线自包含（无任何外链字体/CSS/JS/CDN），同时适配 **390px 手机竖屏**（单列流、可横向滚动代码块、零页面横向溢出、大触控目标）和桌面宽屏。
- 必备章节：
  1. 项目定位与三项目作品集拼图对照表（`study-rag` vs `evalqa-harness` vs `factoryops-copilot`）+ 模拟数据明示。
  2. 端到端数据流图与星型模型 ER 图（内嵌高清响应式 SVG，无外链）。
  3. 核心模块职责代码地图（精确到目录与核心函数，可折叠展开）。
  4. 4 段核心 SQL 技法逐行剖析（加权 OEE 守恒、7 日滚动均线 + `LAG()`、80/20 帕累托累计窗口、基线异常检测）+ `EXPLAIN QUERY PLAN` 索引策略。
  5. 关键工程取舍（为什么 SQLite 而不是 Postgres、为什么纯原生 SVG 而不是框架/CDN、为什么双引擎 Agent、怎么防 SQL 注入与 Agent 幻觉）。
  6. **30 秒 & 3 分钟中英双语面试口述稿**（一键切换中/英或折叠卡片，专攻外企一面/二面）。
  7. **外企高频面试追问 12 题逐题拆解**（覆盖捷普/ABB/埃森哲/凯捷常见技术与业务深挖）。

---

## 8. Swarm 分工边界与「草稿 → 对齐审计」检查清单

| 成员 | 独占文件边界（严禁跨界编辑） | 核心产出 |
|---|---|---|
| `data-agent` | `.venv` 修复与 `requirements.txt`、`app/db/*`、`app/sql/*`、`app/kb/**`、`app/agent/**`、`scripts/init_db.py` | 可运行 `.venv`、完整 SQLite 建库与 SOP FTS5 索引、`sql_guard.py`、`query_catalog.py`、双引擎多工具 Agent |
| `web-bi` | `app/api/**`、`app/main.py`、`run.py`、`app/static/**` | FastAPI 全量路由与安全中间件、零依赖原生 Power BI 前端与 SVG 图表、Agent Trace UI、SQL 沙箱 UI |
| `docs-arch` | `docs/architecture.html`、`README.md` | 手机端零溢出架构与面试宝典 HTML、结构清晰的一键运行 `README.md`（终稿填入真实测试与截图） |
| `qa-verifier` | `tests/**`、`scripts/capture_screenshots.py`、`docs/screenshots/**` | 全套 Pytest（数据/SQL/安全/API/Agent/Playwright E2E）、自动化截图、**对所有成员 Draft v1 做对齐审计并提出具体改进项** |
| `monitor` | 只读巡检 | 监控 Swarm 停滞并唤醒卡顿环节 |

### `qa-verifier` 必检对齐清单（每次审计逐条核销）
- [ ] **A1 环境与一键启动**：`.venv` 依赖无冲突，`python run.py` 绑定 `127.0.0.1` 秒启，数据自动就绪。
- [ ] **A2 SQL 数学守恒与窗口函数**：任意筛选下 `abs(Availability * Performance * Quality - OEE) < 0.002`；3 个埋点异常均能被 `anomaly_detection.sql` 检出；核心查询命中索引。
- [ ] **A3 安全护栏**：0 处 `innerHTML`；严格 CSP 无 `unsafe-inline`；`DELETE`/`DROP`/`UPDATE`/`PRAGMA`/`ATTACH`/多语句/注释绕过/系统表访问全部拦截并有单测覆盖；`mode=ro` 引擎级只读生效；CSV 公式注入转义生效。
- [ ] **A4 Power BI 交互**：切片器联动、图表点击交叉筛选（line/reason/heatmap）、查看底层 SQL 抽屉、下钻明细与一键跳 Agent 均实测通过且截图清晰无文字遮挡。
- [ ] **A5 Agent 工具编排与引用**：多步排障（如 `L-SZ-02` 异常）真实调用 ≥3 个工具且同时输出 `[SQL#]` 与 `[SOP#]` 引用；域外与写库请求明确拒答；审计表落库可查；可选 LLM 适配层有 mock 单测。
- [ ] **A6 手机架构 HTML**：Playwright 在 `390×844` 视口下核验 `scrollWidth <= clientWidth`（零横向溢出），SVG 完整渲染，12 题问答与双语口述稿齐全，无外部网络请求。
- [ ] **A7 模拟数据明示与文档一致性**：README 数字与真实 `pytest` / DB 统计 100% 一致，所有截图真实存在且清晰美观，模拟数据声明醒目。
