-- =============================================================================
-- Query ID: anomaly_detection
-- Title: 产线异常波动检测（近 N 天 vs 历史基线 OEE 骤降 / 班次断层 / 高 MTTR 预警）
-- Techniques: Multi-CTE, Multi-table JOIN, Conditional Aggregation, Window RANK()
-- =============================================================================
-- 检测三类典型制造数字化异常信号（按根因指向性优先级归类）：
-- 1) 白班与夜班 OEE 断层 >= 8.0 pp (CRITICAL / NIGHT_SHIFT_GAP) 或 >= 5.0 pp (WARNING)
-- 2) 近期非计划设备故障 MTTR >= 26.0 分钟 (CRITICAL / HIGH_MTTR_BREAKDOWN) 或 >= 22.0 分钟 (WARNING)
-- 3) 近期 OEE 较历史基线骤降 <= -6.0 pp (CRITICAL / OEE_SUDDEN_DROP) 或 <= -3.5 pp (WARNING / OEE_DRIFT)

WITH scoped_runs AS (
    SELECT
        r.*,
        l.factory_id,
        f.factory_name,
        l.line_name,
        l.target_oee,
        CASE
            WHEN r.run_date >= :recent_start THEN 'RECENT'
            ELSE 'BASELINE'
        END AS win_bucket
    FROM fact_production_runs r
    JOIN dim_line l ON r.line_id = l.line_id
    JOIN dim_factory f ON l.factory_id = f.factory_id
    WHERE r.run_date <= :date_end
      AND (:factory_id IS NULL OR l.factory_id = :factory_id)
      AND (:line_id IS NULL OR r.line_id = :line_id)
      AND (:shift_code IS NULL OR r.shift_code = :shift_code)
      AND (:product_id IS NULL OR r.product_id = :product_id)
),
line_compare AS (
    SELECT
        factory_id,
        factory_name,
        line_id,
        line_name,
        target_oee,
        -- 历史基线加权 OEE 与 FPY
        SUM(CASE WHEN win_bucket = 'BASELINE' THEN ideal_cycle_sec * good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN win_bucket = 'BASELINE' THEN planned_minutes ELSE 0 END), 0) AS baseline_oee,
        SUM(CASE WHEN win_bucket = 'BASELINE' THEN good_units ELSE 0 END) * 1.0
            / NULLIF(SUM(CASE WHEN win_bucket = 'BASELINE' THEN total_units ELSE 0 END), 0) AS baseline_fpy,
        -- 近期窗口加权 OEE 与 FPY
        SUM(CASE WHEN win_bucket = 'RECENT' THEN ideal_cycle_sec * good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN win_bucket = 'RECENT' THEN planned_minutes ELSE 0 END), 0) AS recent_oee,
        SUM(CASE WHEN win_bucket = 'RECENT' THEN good_units ELSE 0 END) * 1.0
            / NULLIF(SUM(CASE WHEN win_bucket = 'RECENT' THEN total_units ELSE 0 END), 0) AS recent_fpy,
        -- 近期白班 vs 夜班 OEE 对比
        SUM(CASE WHEN win_bucket = 'RECENT' AND shift_code = 'DAY' THEN ideal_cycle_sec * good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN win_bucket = 'RECENT' AND shift_code = 'DAY' THEN planned_minutes ELSE 0 END), 0) AS recent_day_oee,
        SUM(CASE WHEN win_bucket = 'RECENT' AND shift_code = 'NIGHT' THEN ideal_cycle_sec * good_units / 60.0 ELSE 0 END)
            / NULLIF(SUM(CASE WHEN win_bucket = 'RECENT' AND shift_code = 'NIGHT' THEN planned_minutes ELSE 0 END), 0) AS recent_night_oee,
        AVG(CASE WHEN win_bucket = 'RECENT' THEN downtime_minutes END) AS recent_avg_dt_shift
    FROM scoped_runs
    GROUP BY factory_id, factory_name, line_id, line_name, target_oee

    HAVING COUNT(*) FILTER (WHERE win_bucket='RECENT') > 0
),
-- Reuse the exact same scope for downtime, including product and shift.
recent_events AS (
    SELECT d.* FROM fact_downtime_events d
    JOIN scoped_runs r ON d.run_id=r.run_id
    WHERE r.win_bucket='RECENT' AND d.is_planned=0
),
recent_dt AS (
    SELECT line_id, SUM(duration_minutes) AS recent_unplanned_min,
           AVG(duration_minutes) FILTER (WHERE downtime_category='Equipment') AS recent_mttr_min
    FROM recent_events GROUP BY line_id
),
recent_top_reason AS (
    SELECT
        d.line_id,
        d.reason_code,
        d.reason_label,
        d.equipment_id,
        ROUND(SUM(d.duration_minutes), 1) AS reason_minutes,
        ROW_NUMBER() OVER (
            PARTITION BY d.line_id
            ORDER BY SUM(d.duration_minutes) DESC, d.reason_code ASC
        ) AS rn
    FROM recent_events d
    GROUP BY d.line_id, d.reason_code, d.reason_label, d.equipment_id
),
scored AS (
    SELECT
        lc.factory_id,
        lc.factory_name,
        lc.line_id,
        lc.line_name,
        ROUND(lc.baseline_oee, 4) AS baseline_oee,
        ROUND(lc.recent_oee, 4) AS recent_oee,
        ROUND((lc.recent_oee - lc.baseline_oee) * 100.0, 2) AS oee_drop_pp,
        ROUND(lc.baseline_fpy, 4) AS baseline_fpy,
        ROUND(lc.recent_fpy, 4) AS recent_fpy,
        ROUND((lc.recent_fpy - lc.baseline_fpy) * 100.0, 2) AS fpy_drop_pp,
        ROUND(lc.recent_day_oee, 4) AS recent_day_oee,
        ROUND(lc.recent_night_oee, 4) AS recent_night_oee,
        ROUND((lc.recent_day_oee - lc.recent_night_oee) * 100.0, 2) AS shift_gap_pp,
        ROUND(lc.recent_avg_dt_shift, 1) AS recent_avg_dt_shift,
        ROUND(rd.recent_mttr_min, 1) AS recent_mttr_min,
        COALESCE(rd.recent_unplanned_min, 0.0) AS recent_unplanned_min,
        COALESCE(rtr.reason_code, 'NONE') AS top_reason_code,
        COALESCE(rtr.reason_label, '无') AS top_reason_label,
        COALESCE(rtr.equipment_id, 'NONE') AS top_equipment_id,
        -- Thresholds are evaluated before display rounding. NULL means not comparable.
        CASE WHEN (lc.recent_day_oee-lc.recent_night_oee)*100 >= 8 THEN 2
             WHEN (lc.recent_day_oee-lc.recent_night_oee)*100 >= 5 THEN 1 ELSE 0 END AS gap_level,
        CASE WHEN rd.recent_mttr_min >= 26 THEN 2
             WHEN rd.recent_mttr_min >= 22 THEN 1 ELSE 0 END AS repair_level,
        CASE WHEN (lc.recent_oee-lc.baseline_oee)*100 <= -6 THEN 2
             WHEN (lc.recent_oee-lc.baseline_oee)*100 <= -3.5 THEN 1 ELSE 0 END AS drop_level
    FROM line_compare lc
    LEFT JOIN recent_dt rd ON lc.line_id = rd.line_id
    LEFT JOIN recent_top_reason rtr ON lc.line_id = rtr.line_id AND rtr.rn = 1
),
levels AS (
    SELECT *, MAX(gap_level,repair_level,drop_level) AS level,
           (baseline_oee IS NOT NULL) + (shift_gap_pp IS NOT NULL)
               + (recent_mttr_min IS NOT NULL) AS evaluable_signals
    FROM scored
),
classified AS (
    SELECT *, CASE WHEN evaluable_signals=0 THEN 'INSUFFICIENT_DATA'
                   WHEN level=2 THEN 'CRITICAL' WHEN level=1 THEN 'WARNING' ELSE 'NORMAL' END AS severity,
           CASE WHEN evaluable_signals=0 THEN 'INSUFFICIENT_DATA' WHEN level=0 THEN 'STABLE'
                WHEN gap_level=level THEN 'NIGHT_SHIFT_GAP'
                WHEN repair_level=level THEN 'HIGH_MTTR_BREAKDOWN'
                WHEN level=2 THEN 'OEE_SUDDEN_DROP' ELSE 'OEE_DRIFT' END AS anomaly_type
    FROM levels
)
SELECT *,
    RANK() OVER (
        ORDER BY
            CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 WHEN 'NORMAL' THEN 2 ELSE 3 END ASC,
            oee_drop_pp ASC,
            recent_mttr_min DESC
    ) AS alert_rank
FROM classified
ORDER BY alert_rank ASC, line_id ASC;
