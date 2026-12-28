-- One row per machine, ranked before any line or reason is selected.
-- A downtime event is a repair proxy only when explicitly classified Equipment.
WITH machines AS (
    SELECT d.line_id, d.equipment_id, e.equipment_name,
           GROUP_CONCAT(DISTINCT d.reason_code) FILTER (WHERE d.downtime_category='Equipment') AS repair_codes,
           COUNT(*) AS unplanned_events, AVG(d.duration_minutes) AS avg_stop_min,
           COUNT(*) FILTER (WHERE d.downtime_category='Equipment') AS failures,
           AVG(d.duration_minutes) FILTER (WHERE d.downtime_category='Equipment') AS mttr_min
    FROM fact_downtime_events d
    JOIN fact_production_runs r ON r.run_id=d.run_id
    JOIN dim_line l ON l.line_id=d.line_id
    JOIN dim_equipment e ON e.equipment_id=d.equipment_id
    WHERE d.event_date BETWEEN :date_start AND :date_end AND d.is_planned=0
      AND (:factory_id IS NULL OR l.factory_id=:factory_id)
      AND (:equipment_id IS NULL OR d.equipment_id=:equipment_id)
      AND (:line_id IS NULL OR d.line_id=:line_id)
      AND (:product_id IS NULL OR r.product_id=:product_id)
      AND (:shift_code IS NULL OR d.shift_code=:shift_code)
    GROUP BY d.line_id, d.equipment_id, e.equipment_name
)
SELECT *, CASE WHEN failures > 0 THEN RANK() OVER (ORDER BY mttr_min DESC) END AS mttr_rank,
       RANK() OVER (ORDER BY avg_stop_min DESC) AS stop_rank
FROM machines ORDER BY mttr_min DESC, equipment_id;
