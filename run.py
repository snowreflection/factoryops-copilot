"""One-click offline launcher for FactoryOps Copilot.

Ensures the deterministic SQLite star-schema database (seed=20261228) and SOP FTS5
index are ready, then starts Uvicorn strictly on the local loopback interface.
"""

from __future__ import annotations

import sys
from pathlib import Path

import uvicorn

PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.config import load_settings
from app.db.seed_data import SIMULATION_SEED, ensure_database_ready

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def main() -> None:
    """Initialize simulated data if needed and launch Uvicorn on 127.0.0.1."""
    settings = load_settings()
    host = settings.host if settings.host in LOOPBACK_HOSTS else "127.0.0.1"
    stats = ensure_database_ready(settings.db_path, settings.sop_dir)

    print("=" * 72)
    print(" FactoryOps Copilot — Offline Manufacturing BI & Multi-Tool AI Workbench")
    print(f" [SIMULATED DATA] Deterministic seed={SIMULATION_SEED} (non-production demo data)")
    print(f" URL          : http://{host}:{settings.port}")
    print(f" Agent Engine : {'llm_function_calling (optional)' if settings.llm_enabled else 'offline_react (100% offline)'}")
    print(f" SOP Sections : {stats.get('sop_sections', 'ready')}")
    print("=" * 72)

    uvicorn.run(
        "app.main:app",
        host=host,
        port=settings.port,
        reload=False,
        log_level="info",
    )


if __name__ == "__main__":
    main()
