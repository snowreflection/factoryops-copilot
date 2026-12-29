# FactoryOps Copilot

**制造运营分析与排障演示** · Python 3.11+ / FastAPI / SQLite FTS5 / 原生 JavaScript + SVG

这个项目用一组可复现的模拟数据回答三个问题。哪条线出现了变化？哪些停机和缺陷值得检查？哪些模拟 SOP 可以作为排查参考？

> 全部生产数据为模拟数据（seed=20261228），覆盖 2026-09-29 至 2026-12-27。8 份 SOP 是独立编写的模拟 Markdown，供检索演示，不能作为现场操作规程。没有使用企业数据、真实生产收益或故障预测准确率。开发使用了 AI 编码辅助。

[离线架构与复现说明](docs/architecture.html) · [技术决策与验证计划](PLAN.md) · [指标约定](app/kb/docs/SOP-07_oee_fpy_mttr_kpi_definitions.md) · [数据回归测试](tests/test_audit_regressions.py) · [提问与比较口径测试](tests/test_review_contracts.py)

![运营看板](docs/screenshots/01_bi_dashboard.png)

## 启动

Windows PowerShell 在仓库根目录运行。首次准备 Python 依赖需要网络或本地安装包，SQLite 需支持窗口函数和 FTS5。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

完全离线安装时，先在同平台、同 Python 版本的联网机器上用 `python -m pip download -r requirements.txt -d D:\wheels` 准备依赖。将该目录复制到离线机器，创建虚拟环境后用以下命令替代上面的安装命令。

```powershell
.\.venv\Scripts\python.exe -m pip install --no-index --find-links D:\wheels -r requirements.txt
```

依赖就绪后，每次离线启动只需一条命令。默认无模型密钥，无 CDN。

```powershell
.\.venv\Scripts\python.exe run.py
```

访问 [本地看板](http://127.0.0.1:8010) 或 [健康检查](http://127.0.0.1:8010/health)。双击 `docs/architecture.html` 可独立离线阅读。Ctrl+C 停止服务。

- 默认首次在 `runtime_data/factoryops-v2.db` 创建 3 厂、9 线、27 台设备、6 个产品的模拟库及 SOP 索引。旧版 `factoryops.db` 保留。旧配置请把 `FACTORYOPS_DB_PATH` 指向一个新文件。
- `scripts/init_db.py` 默认只在库不存在时初始化，并复算示例指标。锁定、损坏、未知版本会报错。仅在确认要清空已识别的 v2 模拟库及其审计记录时，停服备份后使用 `--reset`。
- 默认引擎是规则驱动的离线工作流，接口沿用 `offline_react` 名称。如配置 `.env` 中的 `LLM_BASE_URL`、`LLM_MODEL`、`LLM_API_KEY`，自动模式会把提问、范围和部分工具结果发给所选兼容端点，可能产生费用。离线演示请留空，勿输入私人资料。

## 三分钟演示

1. 选择 14 天，点击苏州 `L-SZ-02`。OEE 约为 66.17%，与窗口前全部同范围历史相比下降 21.67 个百分点。查看停机帕累托，点击 `THERMAL_DRIFT` 下钻工单。
2. 打开「查看 SQL」并在实验室运行。保持原文时通过 ID 回放服务器内置查询，编辑后走受限自定义 SQL 通道。比较计划与结果。排行保留同厂其他线，热力图保留其他线与两班，便于切换对照。原因筛选只影响工单和导出。
3. 点击预警行进入助手，核对实际参数与 SOP 章节。清除约束，分别问「L-SZ-01 近14天 OEE 环比上期下降多少？」和「L-SZ-01 近14天 OEE 相比历史基线变化多少？」。同一当期相对上期下降 0.31 个百分点，相对历史基线上升 0.42 个百分点。
4. 问「无锡近30天哪台设备的 MTTR 最高？」。点击 `[SQL#1]` 展开原查询全部 9 行，核对故障 MTTR 最高的 EQ-WX01-PN1（14.30 分钟，91 次）。改问「最低」得到 EQ-WX02-PN1（7.87 分钟，22 次）。EQ-WX03-RF1 有 17 次非计划停机，平均 18.01 分钟，设备故障为零，无法计算故障 MTTR。

### 可以现场验证的边界

| 操作 | 应看到的结果 |
|---|---|
| 看板选 2026-09-30 至 2026-10-29 | 上期仅覆盖 1/30 天，环比留空并显示原因 |
| 选 2026-09-29 单日、L-SZ-02、白班 | 历史、班差、维修三个信号都不可评估，显示样本不足 |
| 截至2026-12-27 近14天 L-SZ-02 OEE 是多少？ | 12 月 14 日至 27 日，66.17% |
| 全厂近30天报废成本是多少？ | 清除约束后合计 ¥637,603.00 |
| 苏州一号线最近两天 OEE 是多少？ | 12 月 26 日至 27 日，87.05% |
| 成都近3天哪种缺陷件数最多？ | SHIFT_MISALIGN，152 件；成本最高的是不同的 SOLDER_BRIDGE，¥4,044.00 |
| 同时要求删工单和查询指标 | 整句拒绝，不调用分析工具，仍在本地记录审计结果 |

| 交叉筛选和 SQL | 工具与证据 |
|---|---|
| ![筛选](docs/screenshots/02_crossfilter_sql_drawer.png) | ![轨迹](docs/screenshots/03_agent_copilot_trace.png) |
| ![SQL 实验室](docs/screenshots/04_sql_sandbox.png) | [手机架构页预览](docs/screenshots/05_architecture_mobile.png) |

## 数据口径和局限

- 1,620 个生产班次、3,002 条停机事件、4,860 条缺陷明细。先按周期分别汇总三类事实，再关联，防止事件与缺陷交叉相乘。报废件数按模拟不良件的 42% 取整，再按缺陷占比分摊整数件数并乘标准成本。
- OEE = 理想良品时间 / 计划时间。A 为运行时间 / 计划时间，P 为理想总产出时间 / 运行时间，Q 为理想良品时间 / 理想总产出时间。FPY 单列为首次良品数 / 总产量。不同节拍下 Q 和 FPY 可以不同。模拟班次计划时间均为 480 分钟，测试另造不等班长反例。
- MTTR 用非计划且分类为 Equipment 的事件平均停机分钟近似。MTBF 是该切片运行时间 / 设备故障次数的代理值。没有设备故障时两项为空。物料和工艺停机计入 OEE 损失及非计划停机，不计入设备维修。
- 趋势以选中范围内有生产的日期为观测点。MA7 是当天及之前六个自然日内有效日 OEE 的均值，窗口从切片起点截断。缺少昨日或上周同日则不显示对应差异。无生产不等于零效率。
- 看板默认 30 天。预警与当前选择同窗，基线取窗口前同维度历史。KPI 环比用紧邻的等长上期。按生产事实表中有记录的不同自然日检查数据源覆盖，两期都完整且同一切片都有生产记录才比较。单个产品无排产不会判为源数据缺失。该检测无法识别某天只导入部分班次的情况。无上下文直接问助手默认 14 天，显式日期或天数优先。预置异常用于功能演示，阈值规则没有在真实工厂校准。占比和同期变化不能证明故障因果。
- 助手一次查询一个日期区间，可用 YYYY-MM-DD、起止日期、近 N 天（如“两天”）或截止日加天数。无法明确解析的日期表达需要改写，不自动替换默认窗口。指定设备用 EQ 编号，支持 MTTR 单机查询和最高/最低排名。环比与历史基线比较支持 OEE。一般异常诊断采用历史基线。多产线自由对比、多个时段、未知编号等超出支持范围，请拆开提问。核对回答中的日期和筛选，规则无法覆盖任意自然语言。
- 看板采用 Power BI 风格交互，交付物为原生 Web 应用，不含 PBIX 或 DAX 工程。离线助手通过有限意图选择工具，依据查询结果分支和构造检索词。可选模型负责工具选择与证据选择，最终事实由服务端渲染。可选模型在总览、异常和设备排名等路径可选证据。指标定义核对治理分类，设备维修核对故障类别和实际故障码。证据缺失、ID 无效、标签不符或不支持的组合回退离线。模型路径以 HTTP Mock 验证，未提供真实模型准确率。

## 工程入口

| 入口 | 职责 |
|---|---|
| [app/sql](app/sql) · [query_catalog.py](app/db/query_catalog.py) | 9 个参数化查询，覆盖总览、趋势、排名、停机、班次、异常、缺陷、设备可靠性与工单 |
| [routes_bi.py](app/api/routes_bi.py) · [app.js](app/static/app.js) | /api/bi 下的筛选、图表、明细和 CSV。工单默认显示前 100 条，CSV 默认上限 5,000，覆盖当前模拟库全部事件 |
| [request.py](app/agent/request.py) | 解析时段、对象、分析目标和排序方向，按维表核对归属 |
| [orchestrator.py](app/agent/orchestrator.py) · [tools.py](app/agent/tools.py) | /api/agent/ask、工具注册、离线与可选模型编排、审计记录 |
| [sop_index.py](app/kb/sop_index.py) | 中英文词元、SQLite FTS5、BM25 排序，8 份示例共 29 节 |
| [routes_sql.py](app/api/routes_sql.py) · [sql_guard.py](app/db/sql_guard.py) | /api/sql/named/{query_id} 仅接收白名单 ID 和筛选值。/api/sql/execute 限表、只读、200 行、约 20 万 VM 指令 |
| [main.py](app/main.py) · [connection.py](app/db/connection.py) | 回环启动、CSP、限流、读写分离。本机单用户演示，无企业认证和行级权限。提问与调用参数保存在本地审计表 |

## 测试和截图

[GitHub Actions 离线回归](https://github.com/snowreflection/factoryops-copilot/actions/workflows/offline-regression.yml) 运行 API 和浏览器用例，不调用外部模型。依赖与 Chromium 的安装步骤需要网络。通过情况以对应提交的实际运行结果为准。

```powershell
.\.venv\Scripts\python.exe -m pytest -q -m "not e2e"
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts\capture_screenshots.py
```

浏览器用例依次尝试 Playwright Chromium、本机 Chrome、Edge。均缺失时可联网执行 `.\.venv\Scripts\python.exe -m playwright install chromium`。浏览器缺失会报错，不跳过测试。截图命令会更新 `docs/screenshots/` 中的五张图。测试使用临时库，建议在未配置外部模型的环境运行。

[MIT License](LICENSE)
