-- =============================================================================
-- Query ID: downtime_pareto
-- Title: 停机故障原因 80/20 帕累托分析（含累计占比与首要故障设备）
-- Techniques: Multi-table JOIN, CTE, ROW_NUMBER(), Cumulative Window SUM() OVER
-- =============================================================================

WITH filtered_dt AS (
    SELECT
        d.event_id,
        d.reason_code,
        d.reason_label,
        d.downtime_category,
        d.is_planned,
        d.duration_minutes,
        d.equipment_id,
        e.equipment_name,
        d.line_id,
        l.factory_id
    FROM fact_downtime_events d
    JOIN fact_production_runs r ON d.run_id = r.run_id
    JOIN dim_equipment e ON d.equipment_id = e.equipment_id
    JOIN dim_line l ON d.line_id = l.line_id
    WHERE d.event_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR d.line_id = :line_id)
      AND (:shift_code IS NULL OR d.shift_code = :shift_code)
      AND (:product_id IS NULL OR r.product_id = :product_id)
      AND (:include_planned = 1 OR d.is_planned = 0)
),
reason_agg AS (
    SELECT
        reason_code,
        reason_label,
        downtime_category,
        MAX(is_planned) AS is_planned,
        COUNT(*) AS event_count,
        ROUND(SUM(duration_minutes), 1) AS total_minutes,
        ROUND(AVG(duration_minutes), 1) AS avg_duration_min
    FROM filtered_dt
    GROUP BY reason_code, reason_label, downtime_category
),
equip_rank AS (
    SELECT
        reason_code,
        equipment_id,
        equipment_name,
        ROUND(SUM(duration_minutes), 1) AS equip_minutes,
        ROW_NUMBER() OVER (
            PARTITION BY reason_code
            ORDER BY SUM(duration_minutes) DESC, equipment_id ASC
        ) AS rn
    FROM filtered_dt
    GROUP BY reason_code, equipment_id, equipment_name
)
SELECT
    ROW_NUMBER() OVER (ORDER BY ra.total_minutes DESC, ra.reason_code ASC) AS pareto_rank,
    ra.reason_code,
    ra.reason_label,
    ra.downtime_category,
    ra.is_planned,
    ra.event_count,
    ra.total_minutes,
    ra.avg_duration_min,
    ROUND(ra.total_minutes * 100.0 / NULLIF(SUM(ra.total_minutes) OVER (), 0), 2) AS share_pct,
    ROUND(
        SUM(ra.total_minutes) OVER (
            ORDER BY ra.total_minutes DESC, ra.reason_code ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) * 100.0 / NULLIF(SUM(ra.total_minutes) OVER (), 0),
        2
    ) AS cumulative_pct,
    er.equipment_id AS top_equipment_id,
    er.equipment_name AS top_equipment_name,
    er.equip_minutes AS top_equipment_minutes
FROM reason_agg ra
LEFT JOIN equip_rank er ON ra.reason_code = er.reason_code AND er.rn = 1
ORDER BY ra.total_minutes DESC, ra.reason_code ASC;
