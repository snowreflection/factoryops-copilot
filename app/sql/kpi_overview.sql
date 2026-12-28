-- =============================================================================
-- Query ID: kpi_overview
-- Title: 核心制造 KPI 总览（加权 OEE / 可用率 / 性能率 / 时间质量率 Q / 计件 FPY / MTBF / MTTR 及环比）
-- Techniques: Multi-table JOIN, CTE, Conditional Aggregation, Weighted Ratio Rollup
-- =============================================================================
-- 说明：OEE 不能对班次 OEE 简单算术平均，必须先汇总分子分母再做比率计算，
-- 才能保证在任意工厂/产线/班次切片组合下严格满足 OEE = Availability * Performance * Quality。

WITH filtered_runs AS (
    SELECT
        r.run_id,
        r.run_date,
        r.shift_code,
        r.line_id,
        l.factory_id,
        r.product_id,
        r.planned_minutes,
        r.downtime_minutes,
        r.operating_minutes,
        r.ideal_cycle_sec,
        r.total_units,
        r.good_units,
        r.scrap_units,
        r.rework_units,
        CASE
            WHEN r.run_date BETWEEN :date_start AND :date_end THEN 'CURRENT'
            WHEN r.run_date BETWEEN :prev_start AND :prev_end THEN 'PREVIOUS'
        END AS period_bucket
    FROM fact_production_runs r
    JOIN dim_line l ON r.line_id = l.line_id
    JOIN dim_factory f ON l.factory_id = f.factory_id
    JOIN dim_product p ON r.product_id = p.product_id
    WHERE r.run_date BETWEEN :prev_start AND :date_end
      AND (:factory_id IS NULL OR f.factory_id = :factory_id)
      AND (:line_id IS NULL OR l.line_id = :line_id)
      AND (:shift_code IS NULL OR r.shift_code = :shift_code)
      AND (:product_id IS NULL OR p.product_id = :product_id)
),
-- Coverage is a property of the source calendar. A product need not run every day.
calendar AS (
    SELECT COUNT(DISTINCT run_date) FILTER (WHERE run_date BETWEEN :prev_start AND :prev_end) AS previous_covered_days,
           COUNT(DISTINCT run_date) FILTER (WHERE run_date BETWEEN :date_start AND :date_end) AS current_covered_days,
           julianday(:date_end) - julianday(:date_start) + 1 AS required_days
    FROM fact_production_runs
    WHERE run_date BETWEEN :prev_start AND :date_end
),
run_agg AS (
    SELECT
        period_bucket,
        COUNT(*) AS shift_count,
        SUM(planned_minutes) AS total_planned_min,
        SUM(downtime_minutes) AS total_downtime_min,
        SUM(operating_minutes) AS total_operating_min,
        SUM(ideal_cycle_sec * total_units / 60.0) AS ideal_total_min,
        SUM(ideal_cycle_sec * good_units / 60.0) AS ideal_good_min,
        SUM(total_units) AS total_units,
        SUM(good_units) AS good_units,
        SUM(scrap_units) AS scrap_units,
        SUM(rework_units) AS rework_units
    FROM filtered_runs
    WHERE period_bucket IS NOT NULL
    GROUP BY period_bucket
),
dt_agg AS (
    SELECT
        fr.period_bucket,
        SUM(CASE WHEN d.is_planned = 0 THEN d.duration_minutes ELSE 0 END) AS unplanned_dt_min,
        SUM(CASE WHEN d.is_planned = 0 THEN 1 ELSE 0 END) AS unplanned_events,
        -- Only simulated equipment faults represent repair work. Material/process losses still count in OEE.
        COUNT(*) FILTER (WHERE d.is_planned=0 AND d.downtime_category='Equipment') AS failures,
        SUM(d.duration_minutes) FILTER (WHERE d.is_planned=0 AND d.downtime_category='Equipment') AS repair_min
    FROM fact_downtime_events d
    JOIN filtered_runs fr ON d.run_id = fr.run_id
    WHERE fr.period_bucket IS NOT NULL
    GROUP BY fr.period_bucket
),
defect_agg AS (
    SELECT
        fr.period_bucket,
        SUM(q.defect_qty) AS total_defect_qty,
        ROUND(SUM(q.scrap_cost), 2) AS total_scrap_cost
    FROM fact_quality_defects q
    JOIN filtered_runs fr ON q.run_id = fr.run_id
    WHERE fr.period_bucket IS NOT NULL
    GROUP BY fr.period_bucket
)
SELECT
    ra.period_bucket,
    cal.previous_covered_days, cal.current_covered_days,
    ra.shift_count,
    ROUND(ra.total_planned_min, 1) AS total_planned_min,
    ROUND(ra.total_operating_min, 1) AS total_operating_min,
    ROUND(ra.total_downtime_min, 1) AS total_downtime_min,
    ROUND(COALESCE(da.unplanned_dt_min, 0), 1) AS unplanned_downtime_min,
    COALESCE(da.unplanned_events, 0) AS unplanned_events,
    ra.total_units,
    ra.good_units,
    ra.scrap_units,
    ra.rework_units,
    COALESCE(qa.total_defect_qty, 0) AS total_defect_qty,
    COALESCE(qa.total_scrap_cost, 0.0) AS total_scrap_cost,
    COALESCE(da.failures, 0) AS equipment_failures,
    -- Q must weight pieces by their own ideal cycle. FPY remains a separate piece ratio.
    ra.ideal_good_min / NULLIF(ra.ideal_total_min, 0) AS quality_oee,
    ra.total_operating_min / NULLIF(ra.total_planned_min, 0) AS availability,
    ra.ideal_total_min / NULLIF(ra.total_operating_min, 0) AS performance,
    ROUND(CAST(ra.good_units AS REAL) / NULLIF(ra.total_units, 0), 4) AS quality_fpy,
    ra.ideal_good_min / NULLIF(ra.total_planned_min, 0) AS oee,
    ROUND(ra.total_operating_min / NULLIF(da.failures, 0), 1) AS mtbf_min,
    ROUND(da.repair_min / NULLIF(da.failures, 0), 1) AS mttr_min
FROM run_agg ra
CROSS JOIN calendar cal
LEFT JOIN dt_agg da ON ra.period_bucket = da.period_bucket
LEFT JOIN defect_agg qa ON ra.period_bucket = qa.period_bucket
-- Suppress partial comparisons in BI, SQL replay and both planners alike.
WHERE ra.period_bucket = 'CURRENT'
   OR (cal.previous_covered_days = cal.required_days AND cal.current_covered_days = cal.required_days)
ORDER BY CASE WHEN ra.period_bucket = 'CURRENT' THEN 0 ELSE 1 END;
