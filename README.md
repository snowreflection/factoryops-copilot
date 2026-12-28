# FactoryOps Copilot

**离线制造运营 SQL 分析建模 + Power BI 风格交互看板 + 双引擎多工具排障 Agent（纯模拟数据演示）**

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-2563EB)
![Tests](https://img.shields.io/badge/Tests-122%20passed-059669)
![Offline First](https://img.shields.io/badge/Mode-100%25%20Offline%20Default-059669)
![Data](https://img.shields.io/badge/Data-Simulated%20seed%3D20261228-D97706)
![License: MIT](https://img.shields.io/badge/License-MIT-lightgrey)

> **开源、模拟数据与开发说明**：本项目为 2026 年 12 月完成的开源制造数字化求职展示项目，用于补齐现有作品集（`study-rag`、`evalqa-harness`）之外的 **SQL 星型数仓分析建模**、**Power BI 风格离线交互看板**与**多工具协同 Agent 排障及安全护栏**实践证据。开发过程中使用 AI 辅助编码加速实现，本人负责星型模型与指标口径设计、安全护栏边界、测试用例验收及架构复盘。
> - **模拟数据明示**：本系统全部 3 座工厂（苏州 / 无锡 / 成都）、9 条产线、27 台设备、6 类产品、90 天生产班次（`2026-09-29` ~ `2026-12-27`，共 `1,620` 个班次、`3,002` 条停机事件、`4,860` 条质量缺陷）及 8 份工艺维修 SOP（`29` 个检索章节）均由本地确定性种子（`seed=20261228`）生成，且数据库维度表带有 `dim_factory.is_simulated = 1` 强约束，**非任何真实企业生产业务数据**。
> - **架构与面试深挖文档**：查看单文件 100% 离线响应式架构手册 [**`docs/architecture.html`**](docs/architecture.html)（兼容 390px 手机竖屏零横向溢出与桌面阅读，含内嵌 SVG 架构图/星型 ER 图、4 段核心 SQL 逐行剖析、工程取舍、30 秒 & 3 分钟中英双语口述稿及外企高频追问 12 题）。

---

## 1. 界面预览

> 截图由 `scripts/capture_screenshots.py` 通过 Playwright 无头浏览器自动采集（桌面 `1440×900` + 移动端 `390×844`）。

| Power BI 运营总览（4 原生 SVG 交互图） | 产线交叉筛选 + 底层 SQL 源码抽屉 |
|---|---|
| ![01_bi_dashboard](docs/screenshots/01_bi_dashboard.png) | ![02_crossfilter_sql_drawer](docs/screenshots/02_crossfilter_sql_drawer.png) |
| **Agent 排障助手 + 多步 Tool Trace 与双源引用** | **只读 SQL 沙箱 + EXPLAIN QUERY PLAN** |
| ![03_agent_copilot_trace](docs/screenshots/03_agent_copilot_trace.png) | ![04_sql_sandbox](docs/screenshots/04_sql_sandbox.png) |

<details>
<summary>点击查看移动端（390×844）架构手册预览图（<code>docs/architecture.html</code>）</summary>

![05_architecture_mobile](docs/screenshots/05_architecture_mobile.png)

</details>

---

## 2. 系统架构

~~~text
离线零 CDN 浏览器界面 (app/static/index.html · styles.css · charts.js · app.js)
  ├─ 视图 1 · Power BI 运营看板：多维切片器 + 4 纯原生 SVG 图交叉筛选 + 查看 SQL 抽屉 + 下钻/CSV 导出
  ├─ 视图 2 · AI 排障助手：对话区 + 实时 Tool Trace 面板 + [SQL#N] / [SOP#N] 证据卡片 + 审计历史
  └─ 视图 3 · 只读 SQL 实验室：Schema 字段树 + 模板一键载入 + EXPLAIN QUERY PLAN + 写操作拦截演示
       │  HTTP 安全边界 (app/main.py · 仅绑定 127.0.0.1:8010)
       │  Strict CSP (无 unsafe-inline) · X-Frame-Options: DENY · nosniff · X-Request-ID · 600 RPM 限流
       ▼
FastAPI 后端服务 (app/api/)
  ├─ routes_bi.py    -> QueryCatalog (app/db/query_catalog.py) -> 8 个白名单命名 SQL (app/sql/*.sql)
  ├─ routes_sql.py   -> SafeSqlRunner (app/db/sql_guard.py)    -> 多层词法/白名单/LIMIT/VM 超时护栏
  └─ routes_agent.py -> AgentOrchestrator (app/agent/)
        ├─ 前置护栏：阻断写库/注入意图与制造域外闲聊 (status="refused")
        ├─ 双引擎规划：默认 offline_react（零密钥确定性多步 ReAct）| 可选 llm_function_calling（超时自动降级）
        └─ ToolRegistry（6 标准化工具）：SQL 分析工具 + FTS5 SOP 检索 (app/kb/sop_index.py) + 只读 SQL
       │
       ▼
SQLite 最小权限读写分离 (app/db/connection.py · runtime_data/factoryops.db)
  ├─ 严格只读通道 (?mode=ro + PRAGMA query_only=ON + VM progress_handler)
  │    ├─ 星型数仓：4 维度表 + 3 事实表 + 3 只读宽表视图 + 6 复合索引
  │    └─ 工艺知识库：sop_sections + sop_sections_fts（纯 stdlib CJK 2-gram + EN BM25）
  └─ 受控读写通道 (WAL + foreign_keys=ON)：仅用于建库初始化、SOP 建索引与 agent_runs/agent_tool_calls 审计落库
~~~

---

## 3. 核心能力亮点

### 3.1 制造星型数仓与 8 个独立命名 SQL 分析查询
- **Kimball 星型模型（`app/db/schema.sql`）**：
  - 4 张维度表：`dim_factory`（3 工厂）、`dim_line`（9 产线）、`dim_equipment`（27 设备）、`dim_product`（6 产品）。
  - 3 张不同粒度事实表：`fact_production_runs`（班次产出，`1,620` 行）、`fact_downtime_events`（停机工单事件，`3,002` 行）、`fact_quality_defects`（缺陷与报废成本，`4,860` 行）。
  - 3 个只读宽表视图：`v_daily_line_oee`、`v_downtime_detail`、`v_quality_detail`；6 个复合 B-Tree 索引供 `EXPLAIN QUERY PLAN` 验证命中。
- **SEMI E10 / ISO 22400 加权 OEE 数学守恒**：先对分子分母做可加汇总（`SUM`）再求比，杜绝“对班次 OEE 直接算术平均”的统计谬误，任意切片均满足 `Availability × Performance × Quality = OEE`（实跑全量 90 天加权 OEE `85.52%`，`|A×P×Q - OEE| = 0.000101`）。
- **3 个可复现埋点运营异常**（`app/db/seed_data.py`，14 天窗口 3 线全部检出、其余 6 线 0 误报）：
  1. **苏州 SMT-2号线 (`L-SZ-02`，近 14 天 · `OEE_SUDDEN_DROP`)**：回流焊炉 `EQ-SZ02-RF1` 频发 `THERMAL_DRIFT` 导致 `SOLDER_VOID` / `COLD_SOLDER` 激增，OEE 降至 `66.17%`（较基线 `-21.67pp`），命中 `SOP-01`。
  2. **无锡 工控主板-1号线 (`L-WX-01`，近 21 天夜班 · `NIGHT_SHIFT_GAP`)**：高速贴片机 `EQ-WX01-PN1` 频发 `FEEDER_JAM` 与 `MISSING_COMPONENT`，近 14 天白夜班 OEE 断层 `+20.84pp`，命中 `SOP-02` & `SOP-06`。
  3. **成都 电源装配-3号线 (`L-CD-03`，近 30 天 · `HIGH_MTTR_BREAKDOWN`)**：六轴机械臂伺服单元 `EQ-CD03-RB1` 发生低频长耗时 `SERVO_ALARM`，拉高整线非计划停机 MTTR（近 14 天 `31.4 min` / 近 30 天 `27.7 min`），命中 `SOP-05`。

| Query ID | 文件 | 核心 SQL 技法 |
|---|---|---|
| `kpi_overview` | `app/sql/kpi_overview.sql` | 多表 JOIN、CTE、单扫描当期/上期条件分桶、加权 OEE/FPY/MTBF/MTTR |
| `oee_daily_trend` | `app/sql/oee_daily_trend.sql` | 7 日滚动均线 `AVG() OVER (ROWS BETWEEN 6 PRECEDING AND CURRENT ROW)`、`LAG(1)`/`LAG(7)` |
| `line_ranking` | `app/sql/line_ranking.sql` | `DENSE_RANK()`、`RANK() OVER (PARTITION BY factory_id)`、厂内均线对比、白夜班条件聚合 |
| `downtime_pareto` | `app/sql/downtime_pareto.sql` | `ROW_NUMBER()` 首要故障机台归因 + 80/20 累计占比窗口 `SUM() OVER (ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)` |
| `shift_defect_heatmap` | `app/sql/shift_defect_heatmap.sql` | 产线 × 班次矩阵聚合、`SUM() OVER (PARTITION BY line_id)` 缺陷占比与 Top 缺陷 |
| `anomaly_detection` | `app/sql/anomaly_detection.sql` | 多 CTE 历史基线 vs 近期窗口对比、三类异常信号自动分级、`RANK()` 排序 |
| `quality_defects_breakdown` | `app/sql/quality_defects_breakdown.sql` | 缺陷数量与报废成本帕累托累计占比、SPI/AOI/FCT 工站与首要关联设备 |
| `drilldown_events` | `app/sql/drilldown_events.sql` | 5 表 JOIN 全切片器 + 停机原因交叉筛选分页明细 |

### 3.2 零依赖 Power BI 风格交互看板（`app/static/`）
- 零前端打包框架、零外部 CDN；全部 4 张图表（OEE 趋势+7日均线双线图、产线 OEE 排行条形图、80/20 停机帕累托柱折组合图、产线×班次热力图）均由 `charts.js` 使用原生 SVG DOM 构建。
- 支持日期快捷预设（14D/30D/90D）与自定义范围、工厂/产线/班次/产品联动切片器、点击图表元素触发全页交叉筛选与活跃 Chips 标签、每张图右上角一键「查看 SQL」源码抽屉、CSV 防公式注入导出，以及从异常下钻一键跳转 Agent 诊断。

### 3.3 双引擎多工具排障 Agent 与 CJK FTS5 SOP 知识库
- **6 个标准 OpenAI-compatible 工具**（`app/agent/tools.py`）：`query_kpi_summary`、`detect_line_anomalies`、`analyze_downtime_pareto`、`analyze_quality_defects`、`search_sop_kb`、`run_safe_readonly_sql`。
- **双引擎编排**：默认 `offline_react` 无需任何 API 密钥即可按 SQL 真实返回值动态串联下一步工具（例如检测到 `THERMAL_DRIFT` 后自动检索 `SOP-01`）；配置 `.env` 中的 OpenAI-compatible 参数后自动切换 `llm_function_calling`（如 DeepSeek 或本地 Ollama），超时或故障时自动降级回离线引擎。
- **纯标准库中英 FTS5 检索引擎**（`app/kb/sop_index.py`）：将连续中文切分为 2-gram 并与英文/故障码词元组合写入 `sop_sections_fts`，零外部 NLP/向量包即可精准检索 8 份制造维修与工艺 SOP（`SOP-01` ~ `SOP-08`，共 `29` 个章节）。
- **防幻觉与全链路审计**：强制输出 `[SQL#N]`（数据证据）与 `[SOP#N]`（规程依据）双重引用；对写库请求与制造域外问题前置拒答；所有执行步骤完整落库 `agent_runs` 与 `agent_tool_calls`。

---

## 4. 一键本地运行（Windows PowerShell）

```powershell
# 1) 创建并激活本地虚拟环境
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2) （可选）显式初始化模拟数据库与 SOP 索引，并打印 OEE 守恒校验结果
.\.venv\Scripts\python.exe scripts\init_db.py

# 3) 一键启动服务（自动确保数据库与 SOP 索引就绪，仅绑定 127.0.0.1:8010）
.\.venv\Scripts\python.exe run.py
```

启动后在浏览器访问 `http://127.0.0.1:8010`，或直接双击打开离线架构手册 `docs/architecture.html`。

### 可选：启用 OpenAI-compatible LLM Function Calling

```powershell
Copy-Item .env.example .env
# 编辑 .env 填入 LLM_BASE_URL、LLM_MODEL、LLM_API_KEY（不填则默认 100% 离线运行）
```

### 运行自动化测试与截图脚本

```powershell
# 运行全部非浏览器单元与接口测试（数据/SQL/安全沙箱/BI API/Agent 工具）
.\.venv\Scripts\python.exe -m pytest -q -m "not e2e"

# 安装 Chromium（首次运行 Playwright E2E 需要）并运行端到端桌面 + 390px 移动端回归测试
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe -m pytest -q -m e2e

# 运行完整测试套件
.\.venv\Scripts\python.exe -m pytest -q

# 重新采集 5 张界面演示截图到 docs/screenshots/
.\.venv\Scripts\python.exe scripts\capture_screenshots.py
```

---

## 5. 本机实跑数据与测试结果

### 5.1 确定性模拟数仓统计（`scripts/init_db.py` 实跑输出）

| 维度 / 事实 / 知识库项 | 实跑结果 | 口径说明 |
|---|---:|---|
| 随机种子与时间跨度 | `seed=20261228` · 90 天 | `2026-09-29` ~ `2026-12-27` |
| 维度表（工厂 / 产线 / 设备 / 产品） | **3 / 9 / 27 / 6** | 全部工厂均带 `is_simulated = 1` 约束 |
| `fact_production_runs` | **1,620 行** | 90 天 × 9 产线 × 2 班次（白/夜班） |
| `fact_downtime_events` | **3,002 行** | 含计划内换线与非计划故障工单 |
| `fact_quality_defects` | **4,860 行** | 单班次缺陷合计数与产出不良数精确守恒 |
| `sop_sections` / `sop_sections_fts` | **29 章节** | 来自 `SOP-01` ~ `SOP-08` 共 8 份模拟 SOP |
| 全量 90 天加权 OEE 守恒误差 | `0.000101`（OEE `85.52%`） | 严格满足 `|A × P × Q - OEE| < 0.002` |

### 5.2 自动化测试结果（`.venv` `pytest` 实跑：**122 passed, 0 failed** · 37.19s）

| 测试模块 | 结果 | 覆盖范围 |
|---|---:|---|
| `tests/test_data_and_sql.py` | **24 / 24 通过** | 星型外键完整性、全量与多切片加权 OEE 守恒、窗口函数、3 埋点异常检出、`EXPLAIN QUERY PLAN` 索引命中 |
| `tests/test_sql_guard.py` | **56 / 56 通过** | SQL 注入、多语句、写/DDL/PRAGMA/ATTACH、注释绕过、系统/审计表封禁、行数上限与 `?mode=ro` 内核只读 |
| `tests/test_api_bi.py` | **17 / 17 通过** | 全量 `/api/bi/*`、`/api/sql/*`、`/api/agent/*` 接口、切片组合、CSV 防公式注入、严格 CSP/安全头与限流 |
| `tests/test_agent_tools.py` | **23 / 23 通过** | 多步根因排障（`L-SZ-02`/`L-WX-01`/`L-CD-03`）、`[SQL#]`+`[SOP#]` 双引用、中英写库与域外拒答、审计落库、Mock LLM 降级 |
| `tests/test_e2e_ui.py` | **2 / 2 通过** | Playwright 桌面 `1440×900` 全交互（切片/交叉筛选/View SQL/Agent Trace/SQL 沙箱）+ 移动端 `390×844` 零横向溢出回归 |
| **合计** | **122 / 122 通过** | **0 failed** · 静态安全扫描 0 违规 · 5 张演示截图全部核验通过 |

---

## 6. REST API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/health` | 服务健康状态、数据日期范围、表行数、LLM 启用状态与模拟数据声明 |
| `GET` | `/api/bi/filters` | 可选工厂、产线、产品、班次、日期边界及 14D/30D/90D 快捷预设 |
| `GET` | `/api/bi/overview` | 当期与上期加权 OEE / A / P / Q / FPY / MTBF / MTTR 及环比 |
| `GET` | `/api/bi/trend` | 每日 OEE 趋势、7 日滚动均线（MA7）与日/周环比波动 |
| `GET` | `/api/bi/lines` | 产线 OEE 排行、厂内均值偏差与白夜班断层对比 |
| `GET` | `/api/bi/pareto` | 停机原因 80/20 帕累托分析（支持 `include_planned`）与首要故障设备 |
| `GET` | `/api/bi/heatmap` | 产线 × 班次 OEE 与不良率热力矩阵及各班次 Top 缺陷 |
| `GET` | `/api/bi/anomalies` | 基线 vs 近 N 天产线异常预警列表（支持 `recent_days`） |
| `GET` | `/api/bi/defects` | 质量缺陷数量、报废成本累计占比与检出工站拆解 |
| `GET` | `/api/bi/drilldown` | 停机故障工单下钻明细（支持全切片器 + `reason_code` 交叉筛选与 `limit`） |
| `GET` | `/api/bi/export.csv` | 导出当前筛选条件下的停机工单 CSV（内置防 Excel 公式注入转义） |
| `GET` | `/api/bi/sql-catalog` · `/{query_id}` | 列出或按白名单 ID 获取底层 `.sql` 源码与 SQL 技法标注 |
| `GET` | `/api/sql/schema` | 返回 SQL 沙箱白名单表/视图结构、样本行数与预设练习 SQL |
| `POST` | `/api/sql/execute` | 在只读安全沙箱中执行查询并返回结果集与 `EXPLAIN QUERY PLAN` |
| `POST` | `/api/agent/ask` | 提交运营排障问题，返回结构化回答、Tool Trace、双源引用与审计 ID |
| `GET` | `/api/agent/tools` | 返回 6 个 Agent 工具的 OpenAI-compatible JSON Schema 与默认引擎模式 |
| `GET` | `/api/agent/history` | 返回 `agent_runs` 与 `agent_tool_calls` 近期审计历史 |
| `GET` | `/api/agent/sops` | 返回 8 份模拟 SOP 文档与章节目录 |

---

## 7. 安全护栏与适用边界

- **只读 SQL 沙箱纵深防御（`app/db/sql_guard.py` + `connection.py`）**：剥离 `--`/`/* */` 注释、禁止多语句分号、仅放行 `SELECT`/`WITH`、封禁全部写/DDL/管理关键词、禁止访问 `sqlite_*` 系统表及内部审计/SOP 表、白名单限定 10 张业务分析表/视图、外层强制 `LIMIT 200`、底层连接强制 SQLite URI `?mode=ro` + `PRAGMA query_only=ON` + VM 200,000 步超时中断。
- **Web 与导出安全（`app/main.py` + `app/api/routes_bi.py` + `app/static/`）**：
  - 严格 `Content-Security-Policy`（无 `unsafe-inline` / `unsafe-eval`，零外链 CDN），配齐 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY`、`Referrer-Policy: no-referrer`、`Permissions-Policy`、`/api/*` `Cache-Control: no-store`、`X-Request-ID` 与每 IP 600 req/min 滑动窗口限流。
  - 前端全部动态内容通过安全 DOM 节点 API 与 `textContent` / `createElementNS` 渲染，杜绝 HTML 字符串拼接注入。
  - CSV 导出对 `= + - @` 及制表符/回车开头的文本字段自动前置单引号中和公式注入。
  - 严格绑定 `127.0.0.1` 回环地址（`app/config.py` 与 `run.py` 均阻止 `0.0.0.0`），不配置宽泛 CORS `*`，错误响应不泄露堆栈或本机绝对路径；API 密钥仅从 `.env` 读取且已忽略。
- **本地单机范围声明（`# TODO(security)`）**：作为本地离线单用户求职演示，未集成企业多租户 OAuth2/OIDC、厂区级 RBAC 与 HTTPS 终止；若部署至共享或生产环境，需置于 TLS 反向代理之后并接入企业 SSO、行级权限及分布式限流。
- **开源协议**：MIT License（见 [`LICENSE`](LICENSE)）。
