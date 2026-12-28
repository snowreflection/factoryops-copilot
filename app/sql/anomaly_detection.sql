-- =============================================================================
-- Query ID: anomaly_detection
-- Title: 产线异常波动检测（近 N 天 vs 历史基线 OEE 骤降 / 班次断层 / 高 MTTR 预警）
-- Techniques: Multi-CTE, Multi-table JOIN, Conditional Aggregation, Window RANK()
-- =============================================================================
-- 检测三类典型制造数字化异常信号（按根因指向性优先级归类）：
-- 1) 白班与夜班 OEE 断层 >= 8.0 pp (CRITICAL / NIGHT_SHIFT_GAP) 或 >= 5.0 pp (WARNING)
-- 2) 近期非计划停机 MTTR >= 26.0 分钟 (CRITICAL / HIGH_MTTR_BREAKDOWN) 或 >= 22.0 分钟 (WARNING)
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
),
recent_dt AS (
    SELECT
        d.line_id,
        SUM(CASE WHEN d.is_planned = 0 THEN d.duration_minutes ELSE 0 END) AS recent_unplanned_min,
        SUM(CASE WHEN d.is_planned = 0 THEN 1 ELSE 0 END) AS recent_unplanned_events,
        ROUND(
            SUM(CASE WHEN d.is_planned = 0 THEN d.duration_minutes ELSE 0 END)
            / NULLIF(SUM(CASE WHEN d.is_planned = 0 THEN 1 ELSE 0 END), 0),
            1
        ) AS recent_mttr_min
    FROM fact_downtime_events d
    WHERE d.event_date BETWEEN :recent_start AND :date_end
    GROUP BY d.line_id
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
    FROM fact_downtime_events d
    WHERE d.event_date BETWEEN :recent_start AND :date_end
      AND d.is_planned = 0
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
        COALESCE(rd.recent_mttr_min, 0.0) AS recent_mttr_min,
        COALESCE(rd.recent_unplanned_min, 0.0) AS recent_unplanned_min,
        COALESCE(rtr.reason_code, 'NONE') AS top_reason_code,
        COALESCE(rtr.reason_label, '无') AS top_reason_label,
        COALESCE(rtr.equipment_id, 'NONE') AS top_equipment_id,
        CASE
            WHEN (lc.recent_oee - lc.baseline_oee) * 100.0 <= -6.0 THEN 'CRITICAL'
            WHEN (lc.recent_day_oee - lc.recent_night_oee) * 100.0 >= 8.0 THEN 'CRITICAL'
            WHEN COALESCE(rd.recent_mttr_min, 0.0) >= 26.0 THEN 'CRITICAL'
            WHEN (lc.recent_oee - lc.baseline_oee) * 100.0 <= -3.5
                 OR COALESCE(rd.recent_mttr_min, 0.0) >= 22.0
                 OR (lc.recent_day_oee - lc.recent_night_oee) * 100.0 >= 5.0 THEN 'WARNING'
            ELSE 'NORMAL'
        END AS severity,
        -- 优先识别最具指向性的根因模式（班次断层 -> 高 MTTR 长停机 -> 全班次 OEE 骤降），便于下游排障路由
        CASE
            WHEN (lc.recent_day_oee - lc.recent_night_oee) * 100.0 >= 8.0 THEN 'NIGHT_SHIFT_GAP'
            WHEN COALESCE(rd.recent_mttr_min, 0.0) >= 26.0 THEN 'HIGH_MTTR_BREAKDOWN'
            WHEN (lc.recent_oee - lc.baseline_oee) * 100.0 <= -6.0 THEN 'OEE_SUDDEN_DROP'
            WHEN (lc.recent_oee - lc.baseline_oee) * 100.0 <= -3.5 THEN 'OEE_DRIFT'
            ELSE 'STABLE'
        END AS anomaly_type
    FROM line_compare lc
    LEFT JOIN recent_dt rd ON lc.line_id = rd.line_id
    LEFT JOIN recent_top_reason rtr ON lc.line_id = rtr.line_id AND rtr.rn = 1
)
SELECT
    *,
    RANK() OVER (
        ORDER BY
            CASE severity WHEN 'CRITICAL' THEN 0 WHEN 'WARNING' THEN 1 ELSE 2 END ASC,
            oee_drop_pp ASC,
            recent_mttr_min DESC
    ) AS alert_rank
FROM scored
ORDER BY alert_rank ASC, line_id ASC;
