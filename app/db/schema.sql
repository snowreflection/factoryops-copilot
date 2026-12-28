-- =============================================================================
-- FactoryOps Copilot — Manufacturing Star Schema (SQLite 3.39+)
-- Simulated SMT & Discrete Electronics Manufacturing Operations Data Warehouse
-- =============================================================================

PRAGMA foreign_keys = ON;

-- -----------------------------------------------------------------------------
-- 1. Dimension Tables (维度表)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS dim_factory (
    factory_id   TEXT PRIMARY KEY,
    factory_name TEXT NOT NULL,
    city         TEXT NOT NULL,
    region       TEXT NOT NULL,
    plant_type   TEXT NOT NULL,
    target_oee   REAL NOT NULL CHECK (target_oee > 0 AND target_oee <= 1.0),
    is_simulated INTEGER NOT NULL DEFAULT 1 CHECK (is_simulated = 1)
);

CREATE TABLE IF NOT EXISTS dim_line (
    line_id          TEXT PRIMARY KEY,
    factory_id       TEXT NOT NULL REFERENCES dim_factory(factory_id),
    line_name        TEXT NOT NULL,
    process_type     TEXT NOT NULL,
    design_cycle_sec REAL NOT NULL CHECK (design_cycle_sec > 0),
    target_oee       REAL NOT NULL CHECK (target_oee > 0 AND target_oee <= 1.0),
    target_fpy       REAL NOT NULL CHECK (target_fpy > 0 AND target_fpy <= 1.0)
);

CREATE TABLE IF NOT EXISTS dim_equipment (
    equipment_id   TEXT PRIMARY KEY,
    line_id        TEXT NOT NULL REFERENCES dim_line(line_id),
    equipment_name TEXT NOT NULL,
    equipment_type TEXT NOT NULL,
    vendor         TEXT NOT NULL,
    install_year   INTEGER NOT NULL,
    criticality    TEXT NOT NULL CHECK (criticality IN ('HIGH', 'MEDIUM', 'LOW'))
);

CREATE TABLE IF NOT EXISTS dim_product (
    product_id      TEXT PRIMARY KEY,
    product_name    TEXT NOT NULL,
    product_family  TEXT NOT NULL,
    unit_std_cost   REAL NOT NULL CHECK (unit_std_cost > 0),
    ideal_cycle_sec REAL NOT NULL CHECK (ideal_cycle_sec > 0)
);

-- -----------------------------------------------------------------------------
-- 2. Fact Tables (事实表)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS fact_production_runs (
    run_id             TEXT PRIMARY KEY,
    run_date           TEXT NOT NULL, -- YYYY-MM-DD
    shift_code         TEXT NOT NULL CHECK (shift_code IN ('DAY', 'NIGHT')),
    line_id            TEXT NOT NULL REFERENCES dim_line(line_id),
    product_id         TEXT NOT NULL REFERENCES dim_product(product_id),
    planned_minutes    REAL NOT NULL CHECK (planned_minutes > 0),
    downtime_minutes   REAL NOT NULL CHECK (downtime_minutes >= 0 AND downtime_minutes < planned_minutes),
    operating_minutes  REAL NOT NULL CHECK (operating_minutes > 0),
    ideal_cycle_sec    REAL NOT NULL CHECK (ideal_cycle_sec > 0),
    total_units        INTEGER NOT NULL CHECK (total_units > 0),
    good_units         INTEGER NOT NULL CHECK (good_units >= 0 AND good_units <= total_units),
    scrap_units        INTEGER NOT NULL CHECK (scrap_units >= 0),
    rework_units       INTEGER NOT NULL CHECK (rework_units >= 0),
    changeover_minutes REAL NOT NULL DEFAULT 0 CHECK (changeover_minutes >= 0)
);

CREATE TABLE IF NOT EXISTS fact_downtime_events (
    event_id          TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES fact_production_runs(run_id),
    event_date        TEXT NOT NULL, -- YYYY-MM-DD
    shift_code        TEXT NOT NULL CHECK (shift_code IN ('DAY', 'NIGHT')),
    line_id           TEXT NOT NULL REFERENCES dim_line(line_id),
    equipment_id      TEXT NOT NULL REFERENCES dim_equipment(equipment_id),
    downtime_category TEXT NOT NULL, -- Equipment / Process / Material / Changeover
    reason_code       TEXT NOT NULL,
    reason_label      TEXT NOT NULL,
    is_planned        INTEGER NOT NULL DEFAULT 0 CHECK (is_planned IN (0, 1)),
    duration_minutes  REAL NOT NULL CHECK (duration_minutes > 0),
    work_order_no     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS fact_quality_defects (
    defect_id         TEXT PRIMARY KEY,
    run_id            TEXT NOT NULL REFERENCES fact_production_runs(run_id),
    defect_date       TEXT NOT NULL, -- YYYY-MM-DD
    shift_code        TEXT NOT NULL CHECK (shift_code IN ('DAY', 'NIGHT')),
    line_id           TEXT NOT NULL REFERENCES dim_line(line_id),
    equipment_id      TEXT NOT NULL REFERENCES dim_equipment(equipment_id),
    product_id        TEXT NOT NULL REFERENCES dim_product(product_id),
    defect_code       TEXT NOT NULL,
    defect_label      TEXT NOT NULL,
    defect_qty        INTEGER NOT NULL CHECK (defect_qty > 0),
    scrap_cost        REAL NOT NULL CHECK (scrap_cost >= 0),
    detection_station TEXT NOT NULL -- SPI / AOI / ICT / FCT
);

-- -----------------------------------------------------------------------------
-- 3. Analytical Views (只读宽表视图，便于 BI 与 SQL 沙箱快速分析)
-- -----------------------------------------------------------------------------

-- Legacy view name. Grain is one production shift, identified by run_id.
CREATE VIEW IF NOT EXISTS v_daily_line_oee AS
SELECT
    r.run_id,
    r.run_date,
    r.shift_code,
    f.factory_id,
    f.factory_name,
    f.city,
    l.line_id,
    l.line_name,
    l.process_type,
    l.target_oee,
    l.target_fpy,
    p.product_id,
    p.product_name,
    p.product_family,
    r.planned_minutes,
    r.downtime_minutes,
    r.operating_minutes,
    r.ideal_cycle_sec,
    r.total_units,
    r.good_units,
    r.scrap_units,
    r.rework_units,
    r.changeover_minutes,
    ROUND(r.operating_minutes / r.planned_minutes, 6) AS availability,
    ROUND((r.ideal_cycle_sec * r.total_units / 60.0) / r.operating_minutes, 6) AS performance,
    ROUND(CAST(r.good_units AS REAL) / r.total_units, 6) AS quality_fpy,
    ROUND((r.ideal_cycle_sec * r.good_units / 60.0) / r.planned_minutes, 6) AS oee
FROM fact_production_runs r
JOIN dim_line l ON r.line_id = l.line_id
JOIN dim_factory f ON l.factory_id = f.factory_id
JOIN dim_product p ON r.product_id = p.product_id;

CREATE VIEW IF NOT EXISTS v_downtime_detail AS
SELECT
    d.event_id,
    d.run_id,
    d.event_date,
    d.shift_code,
    f.factory_id,
    f.factory_name,
    l.line_id,
    l.line_name,
    e.equipment_id,
    e.equipment_name,
    e.equipment_type,
    e.vendor,
    d.downtime_category,
    d.reason_code,
    d.reason_label,
    d.is_planned,
    d.duration_minutes,
    d.work_order_no
FROM fact_downtime_events d
JOIN dim_equipment e ON d.equipment_id = e.equipment_id
JOIN dim_line l ON d.line_id = l.line_id
JOIN dim_factory f ON l.factory_id = f.factory_id;

CREATE VIEW IF NOT EXISTS v_quality_detail AS
SELECT
    q.defect_id,
    q.run_id,
    q.defect_date,
    q.shift_code,
    f.factory_id,
    f.factory_name,
    l.line_id,
    l.line_name,
    e.equipment_id,
    e.equipment_name,
    e.equipment_type,
    p.product_id,
    p.product_name,
    p.product_family,
    q.defect_code,
    q.defect_label,
    q.defect_qty,
    q.scrap_cost,
    q.detection_station
FROM fact_quality_defects q
JOIN dim_equipment e ON q.equipment_id = e.equipment_id
JOIN dim_line l ON q.line_id = l.line_id
JOIN dim_factory f ON l.factory_id = f.factory_id
JOIN dim_product p ON q.product_id = p.product_id;

-- -----------------------------------------------------------------------------
-- 4. SOP Knowledge Base (FTS5 全文检索表) & Agent Audit Tables (审计表)
-- -----------------------------------------------------------------------------

CREATE TABLE IF NOT EXISTS sop_sections (
    section_id    TEXT PRIMARY KEY,
    doc_id        TEXT NOT NULL,
    doc_title     TEXT NOT NULL,
    section_title TEXT NOT NULL,
    category      TEXT NOT NULL,
    tags          TEXT NOT NULL,
    content       TEXT NOT NULL,
    source_file   TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS sop_sections_fts USING fts5(
    section_id UNINDEXED,
    doc_id,
    doc_title,
    section_title,
    tags,
    content,
    search_tokens
);

CREATE TABLE IF NOT EXISTS agent_runs (
    trace_id         TEXT PRIMARY KEY,
    created_at       TEXT NOT NULL,
    question         TEXT NOT NULL,
    engine_mode      TEXT NOT NULL,
    status           TEXT NOT NULL, -- completed / refused / error
    answer_summary   TEXT NOT NULL,
    total_latency_ms REAL NOT NULL,
    tool_count       INTEGER NOT NULL,
    citations_json   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS agent_tool_calls (
    call_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    trace_id       TEXT NOT NULL REFERENCES agent_runs(trace_id) ON DELETE CASCADE,
    step_no        INTEGER NOT NULL,
    tool_name      TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    sql_id         TEXT,
    row_count      INTEGER NOT NULL DEFAULT 0,
    latency_ms     REAL NOT NULL,
    ok             INTEGER NOT NULL CHECK (ok IN (0, 1)),
    summary_json   TEXT NOT NULL
);

-- -----------------------------------------------------------------------------
-- 5. Indexes for Analytical Queries (供 EXPLAIN QUERY PLAN 验证)
-- -----------------------------------------------------------------------------

CREATE INDEX IF NOT EXISTS idx_runs_date_line_shift
    ON fact_production_runs (run_date, line_id, shift_code);

CREATE INDEX IF NOT EXISTS idx_runs_line_date
    ON fact_production_runs (line_id, run_date);

CREATE INDEX IF NOT EXISTS idx_downtime_date_line_reason
    ON fact_downtime_events (event_date, line_id, reason_code);

CREATE INDEX IF NOT EXISTS idx_downtime_equip_date
    ON fact_downtime_events (equipment_id, event_date);

CREATE INDEX IF NOT EXISTS idx_defects_date_line_code
    ON fact_quality_defects (defect_date, line_id, defect_code);

CREATE INDEX IF NOT EXISTS idx_agent_calls_trace
    ON agent_tool_calls (trace_id, step_no);
