"""Deterministic synthetic manufacturing dataset generator (seed=20261228).

IMPORTANT DATA DISCLOSURE:
Every factory, line, machine, shift run, downtime event, and quality defect record
produced by this module is 100% synthetic simulation data for portfolio & testing use.

Three realistic operational anomalies are intentionally planted so both Power BI
cross-filtering and the multi-tool Agent produce verifiable, repeatable root-cause insights:
1. L-SZ-02 (苏州电子装配厂 SMT 2号线) — Last 14 days (2026-12-14 .. 2026-12-27):
   Reflow oven EQ-SZ02-RF1 exhibits THERMAL_DRIFT downtime + SOLDER_VOID / COLD_SOLDER surge.
2. L-WX-01 (无锡工业控制厂 工控主板 1号线) — Last 21 days NIGHT shift:
   Pick-and-place EQ-WX01-PN1 exhibits FEEDER_JAM micro-stops + MISSING_COMPONENT surge.
3. L-CD-03 (成都电源模块厂 电源装配 3号线) — Throughout recent 30 days:
   Robotic cell EQ-CD03-RB1 exhibits fewer but long SERVO_ALARM breakdowns (high MTTR > 48m).
"""

from __future__ import annotations

import random
from tempfile import TemporaryDirectory
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from app.db.connection import get_ro_connection, get_rw_connection

APP_ID = 0x464F5053  # FOPS
SCHEMA_VERSION = 2

SIMULATION_SEED = 20261228
SIM_START_DATE = date(2026, 9, 29)  # 90-day horizon ending 2026-12-27
SIM_DAYS = 90
SHIFT_PLANNED_MINUTES = 480.0  # 8-hour shift

FACTORIES = [
    ("PLT-SZ", "苏州电子装配厂 (模拟)", "苏州", "华东", "SMT & PCBA", 0.85, 1),
    ("PLT-WX", "无锡工业控制厂 (模拟)", "无锡", "华东", "Industrial Control", 0.84, 1),
    ("PLT-CD", "成都电源模块厂 (模拟)", "成都", "西南", "Power Electronics", 0.83, 1),
]

LINES = [
    # (line_id, factory_id, line_name, process_type, design_cycle_sec, target_oee, target_fpy)
    ("L-SZ-01", "PLT-SZ", "苏州 SMT-1号线", "SMT高速贴装", 12.0, 0.85, 0.985),
    ("L-SZ-02", "PLT-SZ", "苏州 SMT-2号线", "SMT高速贴装", 12.0, 0.85, 0.985),
    ("L-SZ-03", "PLT-SZ", "苏州 车规组装-3号线", "PCBA混装", 15.0, 0.84, 0.982),
    ("L-WX-01", "PLT-WX", "无锡 工控主板-1号线", "SMT高速贴装", 14.0, 0.84, 0.980),
    ("L-WX-02", "PLT-WX", "无锡 伺服驱动-2号线", "精密组装", 16.0, 0.84, 0.980),
    ("L-WX-03", "PLT-WX", "无锡 传感模块-3号线", "自动化测试装联", 15.0, 0.83, 0.978),
    ("L-CD-01", "PLT-CD", "成都 电源主板-1号线", "SMT高速贴装", 13.0, 0.83, 0.980),
    ("L-CD-02", "PLT-CD", "成都 逆变器-2号线", "波峰焊装联", 18.0, 0.82, 0.975),
    ("L-CD-03", "PLT-CD", "成都 电源装配-3号线", "机械臂自动装配", 16.0, 0.83, 0.978),
]

PRODUCTS = [
    # (product_id, product_name, product_family, unit_std_cost, ideal_cycle_sec)
    ("PRD-AUTO-ECU", "车载域控主板 ECU-A2", "Automotive", 68.5, 12.0),
    ("PRD-IOT-GW", "工业物联网网关板 GW-500", "Connectivity", 42.0, 12.0),
    ("PRD-PLC-CPU", "PLC 主控模块 CPU-M8", "Industrial", 95.0, 14.0),
    ("PRD-SRV-DRV", "伺服驱动控制板 DRV-24", "Motion", 82.0, 16.0),
    ("PRD-PSU-3K", "服务器电源模块 PSU-3000", "Power", 56.0, 13.0),
    ("PRD-INV-CTRL", "储能逆变控制板 INV-C6", "Power", 74.0, 16.0),
]

LINE_DEFAULT_PRODUCTS = {
    "L-SZ-01": ["PRD-AUTO-ECU", "PRD-IOT-GW"],
    "L-SZ-02": ["PRD-AUTO-ECU", "PRD-IOT-GW"],
    "L-SZ-03": ["PRD-AUTO-ECU", "PRD-SRV-DRV"],
    "L-WX-01": ["PRD-PLC-CPU", "PRD-IOT-GW"],
    "L-WX-02": ["PRD-SRV-DRV", "PRD-PLC-CPU"],
    "L-WX-03": ["PRD-PLC-CPU", "PRD-SRV-DRV"],
    "L-CD-01": ["PRD-PSU-3K", "PRD-INV-CTRL"],
    "L-CD-02": ["PRD-INV-CTRL", "PRD-PSU-3K"],
    "L-CD-03": ["PRD-PSU-3K", "PRD-INV-CTRL"],
}

# 3 representative equipment stations per line (27 machines total)
EQUIPMENT_TEMPLATES = [
    ("PN1", "高速贴片机", "Pick & Place", "Fuji-Sim", "HIGH"),
    ("RF1", "十温区回流焊炉", "Reflow Oven", "Heller-Sim", "HIGH"),
    ("AO1", "在线3D AOI检测机", "AOI Inspection", "KohYoung-Sim", "MEDIUM"),
]

# Line L-CD-03 uses a robotic servo cell as station 3 for ABB-aligned automation storytelling
DOWNTIME_REASONS = [
    # (code, label, category, is_planned, equip_suffix, base_dur_min)
    ("FEEDER_JAM", "供料器卡料/抛料停机", "Equipment", 0, "PN1", 10.5),
    ("THERMAL_DRIFT", "回流焊温区漂移报警", "Process", 0, "RF1", 22.0),
    ("AOI_FALSE_CALL", "AOI误报停线复判", "Process", 0, "AO1", 9.0),
    ("SPI_PASTE_CLEAN", "锡膏印刷钢网清洗/偏位", "Process", 0, "PN1", 12.0),
    ("SERVO_ALARM", "机械臂/传送伺服报警", "Equipment", 0, "RB1", 28.0),
    ("CHANGEOVER", "换线调机与首件确认(SMED)", "Changeover", 1, "PN1", 15.0),
    ("MATERIAL_WAIT", "物料齐套待料", "Material", 0, "PN1", 14.0),
]

DEFECT_CATALOG = [
    # (code, label, station, equip_suffix)
    ("SOLDER_VOID", "焊锡空洞/虚焊", "AOI", "RF1"),
    ("COLD_SOLDER", "冷焊/润湿不良", "AOI", "RF1"),
    ("MISSING_COMPONENT", "贴片缺件/立碑", "AOI", "PN1"),
    ("SOLDER_BRIDGE", "锡膏桥连/连锡", "SPI", "PN1"),
    ("SHIFT_MISALIGN", "元件偏移/极性反", "AOI", "AO1"),
    ("FUNCTION_FAIL", "功能测试(FCT)失效", "FCT", "AO1"),
]


def _build_equipment_rows() -> list[tuple[Any, ...]]:
    rows: list[tuple[Any, ...]] = []
    for idx, line in enumerate(LINES):
        line_id = line[0]
        short_line = line_id.replace("L-", "").replace("-", "")
        for s_idx, (suffix, cn_name, eq_type, vendor, crit) in enumerate(EQUIPMENT_TEMPLATES):
            if line_id == "L-CD-03" and suffix == "AO1":
                suffix = "RB1"
                cn_name = "六轴机械臂伺服装配单元"
                eq_type = "Robotic Servo Cell"
                vendor = "ABB-Sim"
                crit = "HIGH"
            eq_id = f"EQ-{short_line}-{suffix}"
            eq_name = f"{line[2]} {cn_name}"
            install_year = 2021 + ((idx + s_idx) % 4)
            rows.append((eq_id, line_id, eq_name, eq_type, vendor, install_year, crit))
    return rows


def _pick_equipment(line_id: str, preferred_suffix: str, equip_by_line: dict[str, list[str]]) -> str:
    candidates = equip_by_line[line_id]
    for eq_id in candidates:
        if eq_id.endswith(preferred_suffix):
            return eq_id
    raise ValueError(f"No station {preferred_suffix} on {line_id}")


def _check_owner(path: Path) -> None:
    # A failed read, unrelated database or old demo must never trigger a reset.
    with get_ro_connection(path) as db:
        if (
            db.execute("PRAGMA application_id").fetchone()[0] != APP_ID
            or db.execute("PRAGMA user_version").fetchone()[0] != SCHEMA_VERSION
        ):
            raise ValueError("非当前版本的 FactoryOps 模拟库，已保留原文件。请指定新的 FACTORYOPS_DB_PATH。")
        if not db.execute("SELECT 1 FROM fact_production_runs LIMIT 1").fetchone():
            raise ValueError("模拟库为空，请检查文件或显式重建。")


def generate_seed_database(db_path: Path, reset: bool = False) -> dict[str, Any]:
    """Build off to the side. Explicit reset only accepts a recognized demo."""
    exists = db_path.exists()
    if exists:
        if not reset:
            raise FileExistsError(db_path)
        _check_owner(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=db_path.parent) as folder:
        candidate = Path(folder) / "seed.db"
        stats = _populate(candidate)
        _check_owner(candidate)
        if exists:
            # SQLite backup acquires destination locks, unlike unlinking a live WAL database.
            with get_ro_connection(candidate) as source, get_rw_connection(db_path) as dest:
                if dest.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
                    raise ValueError("数据库已改变，取消重建。")
                source.backup(dest)
        else:
            # Atomic create without overwriting another process's initialization.
            db_path.hardlink_to(candidate)
        return stats


def _populate(db_path: Path) -> dict[str, Any]:
    schema_sql = (Path(__file__).resolve().parent / "schema.sql").read_text(encoding="utf-8")
    rng = random.Random(SIMULATION_SEED)
    equipment_rows = _build_equipment_rows()
    equip_by_line: dict[str, list[str]] = {}
    for eq in equipment_rows:
        equip_by_line.setdefault(eq[1], []).append(eq[0])

    product_map = {p[0]: p for p in PRODUCTS}
    reason_map = {r[0]: r for r in DOWNTIME_REASONS}
    defect_map = {d[0]: d for d in DEFECT_CATALOG}

    run_rows: list[tuple[Any, ...]] = []
    downtime_rows: list[tuple[Any, ...]] = []
    defect_rows: list[tuple[Any, ...]] = []

    event_seq = 1
    defect_seq = 1

    # Line baseline performance profiles so cross-plant comparison looks natural.
    line_base_perf = {
        "L-SZ-01": 0.945,
        "L-SZ-02": 0.938,
        "L-SZ-03": 0.925,
        "L-WX-01": 0.930,
        "L-WX-02": 0.922,
        "L-WX-03": 0.915,
        "L-CD-01": 0.928,
        "L-CD-02": 0.908,
        "L-CD-03": 0.918,
    }

    for day_offset in range(SIM_DAYS):
        cur_date = SIM_START_DATE + timedelta(days=day_offset)
        cur_date_str = cur_date.isoformat()
        days_from_end = (SIM_DAYS - 1) - day_offset  # 0 on 2026-12-27

        for line in LINES:
            line_id = line[0]
            prod_choices = LINE_DEFAULT_PRODUCTS[line_id]

            for shift_code in ("DAY", "NIGHT"):
                product_id = prod_choices[
                    (day_offset + (0 if shift_code == "DAY" else 1)) % len(prod_choices)
                ]
                product = product_map[product_id]
                ideal_cycle_sec = product[4]
                unit_std_cost = product[3]

                run_id = f"RUN-{cur_date.strftime('%Y%m%d')}-{line_id.replace('L-', '')}-{shift_code[0]}"

                # Determine whether this shift hits one of the 3 planted anomalies.
                is_anom_sz02 = line_id == "L-SZ-02" and days_from_end < 14
                is_anom_wx01_night = line_id == "L-WX-01" and shift_code == "NIGHT" and days_from_end < 21
                is_anom_cd03_servo = line_id == "L-CD-03" and days_from_end < 30

                # --- 1) Generate Downtime Events for this Shift ---
                shift_events: list[tuple[str, float]] = []

                # Baseline routine changeover (about 45% of shifts)
                if rng.random() < 0.45:
                    shift_events.append(("CHANGEOVER", round(rng.uniform(11.0, 20.0), 1)))

                # Normal random micro-downtime (1-2 minor events)
                base_event_count = 1 if rng.random() < 0.72 else 2
                normal_codes = [
                    "FEEDER_JAM",
                    "AOI_FALSE_CALL",
                    "SPI_PASTE_CLEAN",
                    "MATERIAL_WAIT",
                    "THERMAL_DRIFT",
                ]
                if line_id == "L-CD-03":
                    normal_codes.append("SERVO_ALARM")

                # The robotic cell replaces the AOI station on this line.
                if line_id == "L-CD-03":
                    normal_codes[normal_codes.index("AOI_FALSE_CALL")] = "FEEDER_JAM"
                for _ in range(base_event_count):
                    code = rng.choice(normal_codes)
                    base_dur = reason_map[code][5]
                    dur = round(max(4.0, rng.gauss(base_dur * 0.72, base_dur * 0.22)), 1)
                    if shift_code == "NIGHT":
                        dur = round(dur * 1.08, 1)
                    shift_events.append((code, dur))

                # Planted Anomaly #1: L-SZ-02 Reflow Oven Thermal Drift (last 14 days)
                if is_anom_sz02:
                    drift_count = 2 if rng.random() < 0.7 else 3
                    for _ in range(drift_count):
                        dur = round(rng.uniform(22.0, 38.0), 1)
                        shift_events.append(("THERMAL_DRIFT", dur))

                # Planted Anomaly #2: L-WX-01 Night Shift Feeder Jam Surge (last 21 days)
                if is_anom_wx01_night:
                    jam_count = rng.randint(3, 5)
                    for _ in range(jam_count):
                        dur = round(rng.uniform(11.0, 20.0), 1)
                        shift_events.append(("FEEDER_JAM", dur))

                # Planted Anomaly #3: L-CD-03 High-MTTR Servo Alarms (last 30 days)
                if is_anom_cd03_servo and rng.random() < 0.58:
                    # Fewer events, but each lasts 48-76 minutes -> pushes MTTR way up
                    dur = round(rng.uniform(48.0, 76.0), 1)
                    shift_events.append(("SERVO_ALARM", dur))

                # Cap total downtime strictly below planned shift time (max 220m)
                raw_dt_total = sum(d for _, d in shift_events)
                if raw_dt_total > 220.0:
                    scale = 215.0 / raw_dt_total
                    shift_events = [(c, round(max(2.0, d * scale), 1)) for c, d in shift_events]

                downtime_minutes = round(sum(d for _, d in shift_events), 1)
                changeover_minutes = round(sum(d for c, d in shift_events if c == "CHANGEOVER"), 1)
                operating_minutes = round(SHIFT_PLANNED_MINUTES - downtime_minutes, 1)

                # --- 2) Compute Production Throughput & Exact OEE-Consistent Counts ---
                perf_factor = line_base_perf[line_id] + rng.gauss(0.0, 0.014)
                if shift_code == "NIGHT":
                    perf_factor -= 0.012
                if is_anom_sz02:
                    perf_factor -= 0.045  # Line slowed down to compensate thermal instability
                if is_anom_wx01_night:
                    perf_factor -= 0.055  # Frequent micro-stops hurt speed efficiency
                perf_factor = max(0.72, min(0.985, perf_factor))

                # Exact integer total_units derived from operating_minutes & ideal_cycle_sec
                max_possible_units = int((operating_minutes * 60.0) / ideal_cycle_sec)
                total_units = max(100, min(max_possible_units, int(round(max_possible_units * perf_factor))))

                # Base defect rate (~1.2% - 2.2%), elevated cleanly under anomalies
                defect_rate = rng.uniform(0.011, 0.021)
                if shift_code == "NIGHT":
                    defect_rate += 0.004
                if is_anom_sz02:
                    defect_rate += rng.uniform(0.048, 0.072)  # FPY drops sharply from ~98.4% to ~92%
                if is_anom_wx01_night:
                    defect_rate += rng.uniform(0.028, 0.044)  # Missing components & tombstone surge
                if is_anom_cd03_servo:
                    defect_rate += rng.uniform(0.008, 0.015)

                total_defects = max(1, int(round(total_units * defect_rate)))
                scrap_units = int(round(total_defects * 0.42))
                rework_units = total_defects - scrap_units
                good_units = max(1, total_units - total_defects)

                run_rows.append(
                    (
                        run_id,
                        cur_date_str,
                        shift_code,
                        line_id,
                        product_id,
                        SHIFT_PLANNED_MINUTES,
                        downtime_minutes,
                        operating_minutes,
                        ideal_cycle_sec,
                        total_units,
                        good_units,
                        scrap_units,
                        rework_units,
                        changeover_minutes,
                    )
                )

                # Emit downtime rows
                for code, dur in shift_events:
                    _, label, category, is_planned, pref_suffix, _ = reason_map[code]
                    eq_id = _pick_equipment(line_id, pref_suffix, equip_by_line)
                    event_id = f"DT-{event_seq:05d}"
                    wo_no = f"WO-{cur_date.strftime('%y%m%d')}-{event_seq:04d}"
                    downtime_rows.append(
                        (
                            event_id,
                            run_id,
                            cur_date_str,
                            shift_code,
                            line_id,
                            eq_id,
                            category,
                            code,
                            label,
                            is_planned,
                            dur,
                            wo_no,
                        )
                    )
                    event_seq += 1

                # --- 3) Distribute total_defects across defect codes so sum(defect_qty) == total_defects ---
                if is_anom_sz02:
                    weights = {
                        "SOLDER_VOID": 0.48,
                        "COLD_SOLDER": 0.30,
                        "SOLDER_BRIDGE": 0.08,
                        "MISSING_COMPONENT": 0.06,
                        "SHIFT_MISALIGN": 0.04,
                        "FUNCTION_FAIL": 0.04,
                    }
                elif is_anom_wx01_night:
                    weights = {
                        "MISSING_COMPONENT": 0.56,
                        "SHIFT_MISALIGN": 0.22,
                        "SOLDER_BRIDGE": 0.08,
                        "SOLDER_VOID": 0.06,
                        "COLD_SOLDER": 0.04,
                        "FUNCTION_FAIL": 0.04,
                    }
                elif is_anom_cd03_servo:
                    weights = {
                        "SHIFT_MISALIGN": 0.34,
                        "FUNCTION_FAIL": 0.28,
                        "SOLDER_BRIDGE": 0.12,
                        "MISSING_COMPONENT": 0.12,
                        "SOLDER_VOID": 0.08,
                        "COLD_SOLDER": 0.06,
                    }
                else:
                    weights = {
                        "SOLDER_BRIDGE": 0.24,
                        "MISSING_COMPONENT": 0.22,
                        "SOLDER_VOID": 0.18,
                        "SHIFT_MISALIGN": 0.15,
                        "COLD_SOLDER": 0.11,
                        "FUNCTION_FAIL": 0.10,
                    }

                # Pick 2-3 defect types per shift and reconcile exact sum
                chosen_codes = rng.sample(list(weights.keys()), k=3)
                # Ensure dominant anomaly defect is always present when anomaly active
                if is_anom_sz02 and "SOLDER_VOID" not in chosen_codes:
                    chosen_codes[0] = "SOLDER_VOID"
                if is_anom_sz02 and "COLD_SOLDER" not in chosen_codes:
                    chosen_codes[1] = "COLD_SOLDER"
                if is_anom_wx01_night and "MISSING_COMPONENT" not in chosen_codes:
                    chosen_codes[0] = "MISSING_COMPONENT"

                w_sum = sum(weights[c] for c in chosen_codes)
                remaining = total_defects
                allocated_scrap = 0
                for idx_c, d_code in enumerate(chosen_codes):
                    if idx_c == len(chosen_codes) - 1:
                        qty = remaining
                    else:
                        qty = max(1, int(round(total_defects * (weights[d_code] / w_sum))))
                        qty = min(qty, max(1, remaining - (len(chosen_codes) - 1 - idx_c)))
                        remaining -= qty
                    if qty <= 0:
                        continue
                    _, d_label, station, pref_suffix = defect_map[d_code]
                    if line_id == "L-CD-03" and pref_suffix == "AO1":
                        pref_suffix = "RB1"
                    eq_id = _pick_equipment(line_id, pref_suffix, equip_by_line)
                    # Round the cumulative allocation so the last group absorbs any remainder.
                    through = total_defects if idx_c == len(chosen_codes) - 1 else total_defects - remaining
                    new_total = round(scrap_units * through / total_defects)
                    scrap_cost = round((new_total - allocated_scrap) * unit_std_cost, 2)
                    allocated_scrap = new_total
                    defect_id = f"DF-{defect_seq:05d}"
                    defect_rows.append(
                        (
                            defect_id,
                            run_id,
                            cur_date_str,
                            shift_code,
                            line_id,
                            eq_id,
                            product_id,
                            d_code,
                            d_label,
                            qty,
                            scrap_cost,
                            station,
                        )
                    )
                    defect_seq += 1

    with get_rw_connection(db_path) as conn:
        conn.executescript(schema_sql)
        conn.execute(f"PRAGMA application_id={APP_ID}")
        conn.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
        conn.executemany(
            """
            INSERT INTO dim_factory (factory_id, factory_name, city, region, plant_type, target_oee, is_simulated)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            FACTORIES,
        )
        conn.executemany(
            """
            INSERT INTO dim_line (line_id, factory_id, line_name, process_type, design_cycle_sec, target_oee, target_fpy)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            LINES,
        )
        conn.executemany(
            """
            INSERT INTO dim_equipment (equipment_id, line_id, equipment_name, equipment_type, vendor, install_year, criticality)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            equipment_rows,
        )
        conn.executemany(
            """
            INSERT INTO dim_product (product_id, product_name, product_family, unit_std_cost, ideal_cycle_sec)
            VALUES (?, ?, ?, ?, ?)
            """,
            PRODUCTS,
        )
        conn.executemany(
            """
            INSERT INTO fact_production_runs (
                run_id, run_date, shift_code, line_id, product_id,
                planned_minutes, downtime_minutes, operating_minutes,
                ideal_cycle_sec, total_units, good_units, scrap_units,
                rework_units, changeover_minutes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            run_rows,
        )
        conn.executemany(
            """
            INSERT INTO fact_downtime_events (
                event_id, run_id, event_date, shift_code, line_id, equipment_id,
                downtime_category, reason_code, reason_label, is_planned,
                duration_minutes, work_order_no
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            downtime_rows,
        )
        conn.executemany(
            """
            INSERT INTO fact_quality_defects (
                defect_id, run_id, defect_date, shift_code, line_id, equipment_id,
                product_id, defect_code, defect_label, defect_qty, scrap_cost,
                detection_station
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            defect_rows,
        )

    return {
        "seed": SIMULATION_SEED,
        "date_start": SIM_START_DATE.isoformat(),
        "date_end": (SIM_START_DATE + timedelta(days=SIM_DAYS - 1)).isoformat(),
        "factories": len(FACTORIES),
        "lines": len(LINES),
        "equipment": len(equipment_rows),
        "products": len(PRODUCTS),
        "production_runs": len(run_rows),
        "downtime_events": len(downtime_rows),
        "quality_defects": len(defect_rows),
    }


def ensure_database_ready(db_path: Path, sop_dir: Path) -> dict[str, Any]:
    """Ensure SQLite star schema, synthetic data, and SOP FTS5 index are initialized."""
    from app.kb.sop_index import index_sop_documents

    stats = {}
    if not db_path.exists():
        stats = generate_seed_database(db_path)
    _check_owner(db_path)
    with get_ro_connection(db_path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM sop_sections").fetchone()[0]
    stats["sop_sections"] = count or index_sop_documents(db_path, sop_dir)
    return stats
