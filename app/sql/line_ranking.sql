-- =============================================================================
-- Query ID: line_ranking
-- Title: 产线绩效排行与厂内均值对比
-- Techniques: Multi-table JOIN, CTE, DENSE_RANK(), RANK() OVER PARTITION, AVG() OVER PARTITION
-- =============================================================================

WITH line_runs AS (
    SELECT
        f.factory_id,
        f.factory_name,
        l.line_id,
        l.line_name,
        l.process_type,
        l.target_oee,
        l.target_fpy,
        COUNT(*) AS shift_count,
        SUM(r.planned_minutes) AS planned_min,
        SUM(r.operating_minutes) AS operating_min,
        SUM(r.downtime_minutes) AS downtime_min,
        SUM(r.total_units) AS total_units,
        SUM(r.good_units) AS good_units,
        SUM(r.operating_minutes) / NULLIF(SUM(r.planned_minutes), 0) AS availability,
        SUM(r.ideal_cycle_sec * r.total_units / 60.0) / NULLIF(SUM(r.operating_minutes), 0) AS performance,
        CAST(SUM(r.good_units) AS REAL) / NULLIF(SUM(r.total_units), 0) AS quality_fpy,
        SUM(r.ideal_cycle_sec * r.good_units / 60.0) / NULLIF(SUM(r.planned_minutes), 0) AS oee,
        -- 条件聚合：分别计算白班和夜班的加权 OEE，快速暴露班次偏差
        SUM(CASE WHEN r.shift_code = 'DAY' THEN r.ideal_cycle_sec * r.good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN r.shift_code = 'DAY' THEN r.planned_minutes ELSE 0 END), 0) AS day_oee,
        SUM(CASE WHEN r.shift_code = 'NIGHT' THEN r.ideal_cycle_sec * r.good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN r.shift_code = 'NIGHT' THEN r.planned_minutes ELSE 0 END), 0) AS night_oee
    FROM fact_production_runs r
    JOIN dim_line l ON r.line_id = l.line_id
    JOIN dim_factory f ON l.factory_id = f.factory_id
    JOIN dim_product p ON r.product_id = p.product_id
    WHERE r.run_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR f.factory_id = :factory_id)
      AND (:line_id IS NULL OR l.line_id = :line_id)
      AND (:shift_code IS NULL OR r.shift_code = :shift_code)
      AND (:product_id IS NULL OR p.product_id = :product_id)
    GROUP BY f.factory_id, f.factory_name, l.line_id, l.line_name, l.process_type, l.target_oee, l.target_fpy
),
line_dt AS (
    SELECT
        d.line_id,
        SUM(CASE WHEN d.is_planned = 0 THEN d.duration_minutes ELSE 0 END) AS unplanned_dt_min,
        SUM(CASE WHEN d.is_planned = 0 THEN 1 ELSE 0 END) AS unplanned_events
    FROM fact_downtime_events d
    JOIN fact_production_runs r ON d.run_id = r.run_id
    JOIN dim_line l ON d.line_id = l.line_id
    WHERE d.event_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR d.line_id = :line_id)
      AND (:shift_code IS NULL OR d.shift_code = :shift_code)
      AND (:product_id IS NULL OR r.product_id = :product_id)
    GROUP BY d.line_id
)
SELECT
    lr.factory_id,
    lr.factory_name,
    lr.line_id,
    lr.line_name,
    lr.process_type,
    lr.shift_count,
    lr.total_units,
    lr.good_units,
    ROUND(lr.availability, 4) AS availability,
    ROUND(lr.performance, 4) AS performance,
    ROUND(lr.quality_fpy, 4) AS quality_fpy,
    ROUND(lr.oee, 4) AS oee,
    ROUND(lr.target_oee, 4) AS target_oee,
    ROUND((lr.oee - lr.target_oee) * 100.0, 2) AS target_gap_pp,
    ROUND(AVG(lr.oee) OVER (PARTITION BY lr.factory_id), 4) AS factory_avg_oee,
    ROUND((lr.oee - AVG(lr.oee) OVER (PARTITION BY lr.factory_id)) * 100.0, 2) AS vs_factory_avg_pp,
    DENSE_RANK() OVER (ORDER BY lr.oee DESC) AS global_rank,
    RANK() OVER (PARTITION BY lr.factory_id ORDER BY lr.oee DESC) AS factory_rank,
    ROUND(COALESCE(lr.day_oee, 0), 4) AS day_oee,
    ROUND(COALESCE(lr.night_oee, 0), 4) AS night_oee,
    ROUND((COALESCE(lr.day_oee, 0) - COALESCE(lr.night_oee, 0)) * 100.0, 2) AS day_night_gap_pp,
    ROUND(COALESCE(ld.unplanned_dt_min, 0), 1) AS unplanned_dt_min,
    COALESCE(ld.unplanned_events, 0) AS unplanned_events,
    ROUND(COALESCE(ld.unplanned_dt_min, 0) / NULLIF(COALESCE(ld.unplanned_events, 0), 0), 1) AS mttr_min
FROM line_runs lr
LEFT JOIN line_dt ld ON lr.line_id = ld.line_id
ORDER BY lr.oee ASC, lr.line_id ASC;
