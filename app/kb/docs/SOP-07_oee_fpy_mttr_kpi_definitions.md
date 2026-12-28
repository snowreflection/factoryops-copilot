---
doc_id: SOP-07
title: 制造数字化核心指标口径规范（OEE / FPY / MTBF / MTTR / 帕累托）(模拟 SOP)
category: Governance
tags: OEE, FPY, MTBF, MTTR, KPI, 指标口径, 可用率, 性能率, 良品率, 帕累托, 加权聚合, SEMI E10, ISO 22400
---

# SOP-07：制造数字化核心指标口径规范（OEE / FPY / MTBF / MTTR）

> **模拟工厂标准作业指导书（Simulated SOP）**：本文档仅用于 FactoryOps Copilot 制造数字化演示与 Agent 检索测试，口径参考 SEMI E10 与 ISO 22400 国际制造标准。

## 1. OEE 及其三要素加权守恒口径（核心红线）
- **严禁直接对班次 OEE 求算术平均（`AVG(oee)`）！** 跨产线、跨日期或跨班次汇总时，必须先分别汇总分子与分母，再做比率计算：
  - **可用率 Availability (A)** = `SUM(operating_minutes) / SUM(planned_minutes)`，其中 `operating_minutes = planned_minutes - downtime_minutes`。
  - **性能率 Performance (P)** = `SUM(ideal_cycle_sec * total_units / 60.0) / SUM(operating_minutes)`。
  - **良品率 Quality / FPY (Q)** = `SUM(good_units) / SUM(total_units)`。
  - **综合设备效率 OEE** = `SUM(ideal_cycle_sec * good_units / 60.0) / SUM(planned_minutes)`。
- **数学守恒校验**：在任意工厂、产线、班次、产品及日期切片下，上述加权公式严格满足 `OEE = Availability × Performance × Quality`（因中间项 `operating_minutes` 与 `total_units` 在分子分母中精确约分，仅存在小数点四舍五入误差 < 0.002）。
- 行业参考标杆：电子制造 SMT 产线世界级 OEE 通常 ≥ 85%，本模拟工厂各线目标设定为 82%–85%。

## 2. 设备可靠性指标：MTBF 与 MTTR
- **MTBF（平均无故障运行时间，Mean Time Between Failures）**：
  - 口径：`SUM(operating_minutes) / COUNT(unplanned_downtime_events)`（单位：分钟）。
  - 含义：衡量设备稳定运行能力，数值越高说明设备越不易停机；仅统计非计划停机（`is_planned = 0`），不计入计划换线（`CHANGEOVER`）。
- **MTTR（平均修复时长，Mean Time To Repair）**：
  - 口径：`SUM(unplanned_downtime_minutes) / COUNT(unplanned_downtime_events)`（单位：分钟）。
  - 含义：衡量维修团队与备件体系的快速恢复能力，数值越低越好；MTTR 异常偏高（如 ≥ 24–30 分钟）提示存在复杂机电故障、备件缺货或排障 SOP 缺失。

## 3. 质量指标与 80/20 帕累托分析口径
- **直通良率 FPY（First Pass Yield）**：`good_units / total_units`，报废与返工均计为不良损失。
- **80/20 帕累托法则（Pareto Principle）**：按非计划停机总时长或缺陷数量降序排列，使用累计占比窗口函数 `SUM(x) OVER (ORDER BY x DESC ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) / SUM(x) OVER ()`，优先聚焦累计占比前 80% 的少数关键原因（Vital Few）。
