-- =============================================================================
-- Query ID: oee_daily_trend
-- Title: 每日 OEE 趋势与 7 日滚动均线 / 环比波动
-- Techniques: Multi-table JOIN, CTE, Window AVG (7-day Rolling MA), Calendar RANGE
-- =============================================================================

WITH daily_agg AS (
    SELECT
        r.run_date,
        SUM(r.planned_minutes) AS planned_min,
        SUM(r.operating_minutes) AS operating_min,
        SUM(r.downtime_minutes) AS downtime_min,
        SUM(r.total_units) AS total_units,
        SUM(r.good_units) AS good_units,
        SUM(r.ideal_cycle_sec * r.total_units / 60.0) / NULLIF(SUM(r.operating_minutes), 0) AS performance,
        SUM(r.operating_minutes) / NULLIF(SUM(r.planned_minutes), 0) AS availability,
        CAST(SUM(r.good_units) AS REAL) / NULLIF(SUM(r.total_units), 0) AS quality_fpy,
        SUM(r.ideal_cycle_sec * r.good_units / 60.0) / NULLIF(SUM(r.planned_minutes), 0) AS oee
    FROM fact_production_runs r
    JOIN dim_line l ON r.line_id = l.line_id
    JOIN dim_factory f ON l.factory_id = f.factory_id
    JOIN dim_product p ON r.product_id = p.product_id
    WHERE r.run_date BETWEEN :date_start AND :date_end
      AND (:factory_id IS NULL OR f.factory_id = :factory_id)
      AND (:line_id IS NULL OR l.line_id = :line_id)
      AND (:shift_code IS NULL OR r.shift_code = :shift_code)
      AND (:product_id IS NULL OR p.product_id = :product_id)
    GROUP BY r.run_date
)
SELECT
    run_date,
    ROUND(availability, 4) AS availability,
    ROUND(performance, 4) AS performance,
    ROUND(quality_fpy, 4) AS quality_fpy,
    ROUND(oee, 4) AS oee,
    ROUND(
        AVG(oee) OVER (
            -- Range covers seven calendar days. Days without production have no OEE.
            ORDER BY julianday(run_date)
            RANGE BETWEEN 6 PRECEDING AND CURRENT ROW
        ),
        4
    ) AS oee_ma7,
    ROUND(
        (oee - MAX(oee) OVER (
            ORDER BY julianday(run_date) RANGE BETWEEN 1 PRECEDING AND 1 PRECEDING
        )) * 100.0,
        2
    ) AS oee_dod_pp,
    ROUND(
        (oee - MAX(oee) OVER (
            ORDER BY julianday(run_date) RANGE BETWEEN 7 PRECEDING AND 7 PRECEDING
        )) * 100.0,
        2
    ) AS oee_wow_pp,
    ROUND(downtime_min, 1) AS downtime_min,
    total_units,
    good_units
FROM daily_agg
ORDER BY run_date ASC;
