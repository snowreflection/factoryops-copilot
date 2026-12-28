-- =============================================================================
-- Query ID: shift_defect_heatmap
-- Title: 产线 × 班次 OEE 与不良率矩阵热力图
-- Techniques: Multi-table JOIN, Conditional Aggregation, Window Share Calculation
-- =============================================================================

WITH line_shift AS (
    SELECT
        f.factory_id,
        f.factory_name,
        l.line_id,
        l.line_name,
        r.shift_code,
        COUNT(*) AS shift_runs,
        SUM(r.total_units) AS total_units,
        SUM(r.good_units) AS good_units,
        SUM(r.total_units - r.good_units) AS defect_units,
        ROUND(SUM(r.downtime_minutes) / NULLIF(COUNT(*), 0), 1) AS avg_downtime_per_shift,
        ROUND(SUM(r.ideal_cycle_sec * r.good_units / 60.0) / NULLIF(SUM(r.planned_minutes), 0), 4) AS oee,
        ROUND(CAST(SUM(r.good_units) AS REAL) / NULLIF(SUM(r.total_units), 0), 4) AS quality_fpy
    FROM fact_production_runs r
    JOIN dim_line l ON r.line_id = l.line_id
    JOIN dim_factory f ON l.factory_id = f.factory_id
    JOIN dim_product p ON r.product_id = p.product_id
    WHERE r.run_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR f.factory_id = :factory_id)
      AND (:line_id IS NULL OR l.line_id = :line_id)
      AND (:shift_code IS NULL OR r.shift_code = :shift_code)
      AND (:product_id IS NULL OR p.product_id = :product_id)
    GROUP BY f.factory_id, f.factory_name, l.line_id, l.line_name, r.shift_code
),
top_defect AS (
    SELECT
        q.line_id,
        q.shift_code,
        q.defect_code,
        q.defect_label,
        SUM(q.defect_qty) AS qty,
        ROW_NUMBER() OVER (
            PARTITION BY q.line_id, q.shift_code
            ORDER BY SUM(q.defect_qty) DESC, q.defect_code ASC
        ) AS rn
    FROM fact_quality_defects q
    JOIN dim_line l ON q.line_id = l.line_id
    WHERE q.defect_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR q.line_id = :line_id)
      AND (:shift_code IS NULL OR q.shift_code = :shift_code)
      AND (:product_id IS NULL OR q.product_id = :product_id)
    GROUP BY q.line_id, q.shift_code, q.defect_code, q.defect_label
)
SELECT
    ls.factory_id,
    ls.factory_name,
    ls.line_id,
    ls.line_name,
    ls.shift_code,
    ls.shift_runs,
    ls.oee,
    ls.quality_fpy,
    ROUND((1.0 - ls.quality_fpy) * 100.0, 2) AS defect_rate_pct,
    ls.avg_downtime_per_shift,
    ls.defect_units,
    ROUND(
        ls.defect_units * 100.0 / NULLIF(SUM(ls.defect_units) OVER (PARTITION BY ls.line_id), 0),
        1
    ) AS line_defect_share_pct,
    COALESCE(td.defect_code, 'NONE') AS top_defect_code,
    COALESCE(td.defect_label, '无') AS top_defect_label
FROM line_shift ls
LEFT JOIN top_defect td
    ON ls.line_id = td.line_id AND ls.shift_code = td.shift_code AND td.rn = 1
ORDER BY ls.factory_id ASC, ls.line_id ASC, ls.shift_code ASC;
