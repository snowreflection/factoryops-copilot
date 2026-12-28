-- =============================================================================
-- Query ID: drilldown_events
-- Title: 停机故障工单下钻明细（支持切片器与帕累托图交叉筛选）
-- Techniques: 5-table JOIN with Parameterized Cross-Filters & Row Limit
-- =============================================================================

SELECT
    d.event_id,
    d.event_date,
    d.shift_code,
    f.factory_id,
    f.factory_name,
    l.line_id,
    l.line_name,
    e.equipment_id,
    e.equipment_name,
    e.vendor,
    p.product_id,
    p.product_name,
    d.downtime_category,
    d.reason_code,
    d.reason_label,
    d.is_planned,
    ROUND(d.duration_minutes, 1) AS duration_minutes,
    d.work_order_no
FROM fact_downtime_events d
JOIN fact_production_runs r ON d.run_id = r.run_id
JOIN dim_equipment e ON d.equipment_id = e.equipment_id
JOIN dim_line l ON d.line_id = l.line_id
JOIN dim_factory f ON l.factory_id = f.factory_id
JOIN dim_product p ON r.product_id = p.product_id
WHERE d.event_date BETWEEN :date_start AND :date_end
  AND (:factory_id IS NULL OR f.factory_id = :factory_id)
  AND (:line_id IS NULL OR l.line_id = :line_id)
  AND (:shift_code IS NULL OR d.shift_code = :shift_code)
  AND (:product_id IS NULL OR p.product_id = :product_id)
  AND (:event_id IS NULL OR d.event_id = :event_id)
  AND (:reason_code IS NULL OR d.reason_code = :reason_code)
ORDER BY d.event_date DESC, d.duration_minutes DESC, d.event_id DESC
LIMIT :limit;
