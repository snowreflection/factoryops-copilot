"""CLI utility to initialize or rebuild the simulated SQLite database & SOP FTS5 index.

Usage:
    python scripts/init_db.py             # Initialize DB + SOP index and verify OEE math
    python scripts/init_db.py --reset     # Explicitly replace a recognized v2 demo, including history
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow running directly as `python scripts/init_db.py` from repo root or anywhere.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import load_settings
from app.db.query_catalog import QueryCatalog
from app.db.seed_data import ensure_database_ready, generate_seed_database
from app.kb.sop_index import index_sop_documents


def verify_oee_conservation(catalog: QueryCatalog) -> tuple[bool, list[str]]:
    """Verify weighted OEE = Availability * Performance * Quality across full & per-factory slices."""
    min_d, max_d = catalog.get_date_bounds()
    slices = [
        ("ALL (90d)", {"date_start": min_d, "date_end": max_d}),
        ("PLT-SZ (90d)", {"date_start": min_d, "date_end": max_d, "factory_id": "PLT-SZ"}),
        ("PLT-WX (90d)", {"date_start": min_d, "date_end": max_d, "factory_id": "PLT-WX"}),
        ("PLT-CD (90d)", {"date_start": min_d, "date_end": max_d, "factory_id": "PLT-CD"}),
        ("L-SZ-02 (14d)", {"date_start": "2026-12-14", "date_end": max_d, "line_id": "L-SZ-02"}),
    ]

    all_ok = True
    lines: list[str] = []
    for label, params in slices:
        res = catalog.run_named_query("kpi_overview", params, include_explain=False)
        cur = next((r for r in res["rows"] if r["period_bucket"] == "CURRENT"), None)
        if not cur:
            all_ok = False
            lines.append(f"  [FAIL] {label}: no CURRENT row returned")
            continue
        a = float(cur["availability"])
        p = float(cur["performance"])
        q = float(cur["quality_oee"])
        oee = float(cur["oee"])
        diff = abs(a * p * q - oee)
        ok = diff < 1e-10
        if not ok:
            all_ok = False
        status = "OK" if ok else "FAIL"
        lines.append(
            f"  [{status}] {label:<14} A={a:.4f} * P={p:.4f} * Q={q:.4f} = {a * p * q:.4f} "
            f"| OEE={oee:.4f} (diff={diff:.6f}) | MTTR={cur['mttr_min']}m"
        )
    return all_ok, lines


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Initialize FactoryOps Copilot simulated SQLite DB and SOP FTS5 index."
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Replace an existing FactoryOps v2 demo, including audit history.",
    )
    parser.add_argument("--no-reset", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--db-path",
        type=str,
        default=None,
        help="Optional override path for SQLite database file.",
    )
    args = parser.parse_args()

    settings = load_settings(db_path_override=args.db_path)

    if args.no_reset and args.reset:
        parser.error("conflicting reset flags")
    if not args.reset:
        stats = ensure_database_ready(settings.db_path, settings.sop_dir)
    else:
        stats = generate_seed_database(settings.db_path, reset=True)
        stats["sop_sections"] = index_sop_documents(settings.db_path, settings.sop_dir)

    print("=== FactoryOps Copilot Database Initialization ===")
    print(f"DB Path      : {settings.db_path}")
    print(f"Disclaimer   : {settings.data_disclaimer}")
    for key, val in stats.items():
        print(f"  {key:<18}: {val}")

    catalog = QueryCatalog(settings.db_path, settings.sql_dir)
    ok, report_lines = verify_oee_conservation(catalog)
    print("\n=== Weighted OEE Conservation Verification (|A*P*Q - OEE| < 1e-10) ===")
    for line in report_lines:
        print(line)

    anom = catalog.run_named_query("anomaly_detection", {"recent_days": 14}, include_explain=False)
    print("\n=== Planted Anomaly Detection Check (recent 14d vs baseline) ===")
    for row in anom["rows"]:
        if row["severity"] != "NORMAL":
            print(
                f"  [{row['severity']:<8}] {row['line_id']} ({row['anomaly_type']}) "
                f"OEE delta={row['oee_drop_pp']}pp | shift_gap={row['shift_gap_pp']}pp "
                f"| MTTR={row['recent_mttr_min']}m | top={row['top_reason_code']} ({row['top_equipment_id']})"
            )

    if not ok:
        print("\nERROR: Weighted OEE conservation check failed!", file=sys.stderr)
        return 1

    print("\nInitialization and verification succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
