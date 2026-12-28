-- =============================================================================
-- Query ID: quality_defects_breakdown
-- Title: 质检缺陷拆解与报废成本累计占比
-- Techniques: Multi-table JOIN, CTE, Cumulative Window SUM() OVER
-- =============================================================================

WITH defect_agg AS (
    SELECT
        q.defect_code,
        q.defect_label,
        q.detection_station,
        SUM(q.defect_qty) AS total_defect_qty,
        ROUND(SUM(q.scrap_cost), 2) AS total_scrap_cost,
        COUNT(DISTINCT q.run_id) AS affected_shifts
    FROM fact_quality_defects q
    JOIN dim_line l ON q.line_id = l.line_id
    WHERE q.defect_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR q.line_id = :line_id)
      AND (:shift_code IS NULL OR q.shift_code = :shift_code)
      AND (:product_id IS NULL OR q.product_id = :product_id)
    GROUP BY q.defect_code, q.defect_label, q.detection_station
),
top_equip AS (
    SELECT
        q.defect_code,
        q.equipment_id,
        e.equipment_name,
        SUM(q.defect_qty) AS eq_qty,
        ROW_NUMBER() OVER (
            PARTITION BY q.defect_code
            ORDER BY SUM(q.defect_qty) DESC, q.equipment_id ASC
        ) AS rn
    FROM fact_quality_defects q
    JOIN dim_equipment e ON q.equipment_id = e.equipment_id
    JOIN dim_line l ON q.line_id = l.line_id
    WHERE q.defect_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR q.line_id = :line_id)
      AND (:shift_code IS NULL OR q.shift_code = :shift_code)
      AND (:product_id IS NULL OR q.product_id = :product_id)
    GROUP BY q.defect_code, q.equipment_id, e.equipment_name
)
SELECT
    ROW_NUMBER() OVER (ORDER BY da.total_defect_qty DESC, da.defect_code ASC) AS defect_rank,
    da.defect_code,
    da.defect_label,
    da.detection_station,
    da.total_defect_qty,
    da.total_scrap_cost,
    da.affected_shifts,
    ROUND(da.total_defect_qty * 100.0 / NULLIF(SUM(da.total_defect_qty) OVER (), 0), 2) AS share_pct,
    ROUND(
        SUM(da.total_defect_qty) OVER (
            ORDER BY da.total_defect_qty DESC, da.defect_code ASC
            ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW
        ) * 100.0 / NULLIF(SUM(da.total_defect_qty) OVER (), 0),
        2
    ) AS cumulative_pct,
    te.equipment_id AS top_equipment_id,
    te.equipment_name AS top_equipment_name
FROM defect_agg da
LEFT JOIN top_equip te ON da.defect_code = te.defect_code AND te.rn = 1
ORDER BY da.total_defect_qty DESC, da.defect_code ASC;
