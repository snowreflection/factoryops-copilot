"""Shared pytest fixtures for FactoryOps Copilot verification suite.

All fixtures isolate state inside temporary directories so test runs never
mutate `runtime_data/factoryops.db` or leak state across test modules.
"""

from __future__ import annotations

import importlib
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import PROJECT_ROOT, Settings
from app.db.seed_data import ensure_database_ready, generate_seed_database

SIM_DATE_START = "2026-09-29"
SIM_DATE_END = "2026-12-27"


@pytest.fixture(scope="session")
def seeded_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Create a fresh, deterministic SQLite DB with full star schema + SOP FTS5."""
    db_dir = tmp_path_factory.mktemp("factoryops_db")
    db_path = db_dir / "factoryops_test.db"
    sop_dir = PROJECT_ROOT / "app" / "kb" / "docs"
    if sop_dir.exists() and any(sop_dir.glob("*.md")):
        ensure_database_ready(db_path, sop_dir)
    else:
        generate_seed_database(db_path, reset=True)
    return db_path


@pytest.fixture(scope="session")
def test_settings(seeded_db_path: Path) -> Settings:
    """Return Settings bound to the isolated session test database (offline mode)."""
    # Force offline mode in tests unless a specific test explicitly injects mock LLM settings.
    return Settings(
        project_root=PROJECT_ROOT,
        db_path=seeded_db_path,
        sql_dir=PROJECT_ROOT / "app" / "sql",
        sop_dir=PROJECT_ROOT / "app" / "kb" / "docs",
        static_dir=PROJECT_ROOT / "app" / "static",
        host="127.0.0.1",
        port=8010,
        llm_base_url="",
        llm_model="",
        llm_api_key="",
        llm_timeout_seconds=10.0,
        sql_max_rows=200,
        sql_timeout_steps=200_000,
        rate_limit_rpm=600,
    )


@pytest.fixture(scope="session")
def query_catalog(test_settings: Settings):
    from app.db.query_catalog import QueryCatalog

    return QueryCatalog(test_settings.db_path, test_settings.sql_dir)


@pytest.fixture(scope="session")
def sql_runner(test_settings: Settings):
    from app.db.sql_guard import SafeSqlRunner

    return SafeSqlRunner(
        test_settings.db_path,
        max_rows=test_settings.sql_max_rows,
        progress_steps=test_settings.sql_timeout_steps,
    )


@pytest.fixture()
def isolated_db_settings(tmp_path: Path) -> Settings:
    """Function-scoped isolated DB for tests that write audit logs or test mutations."""
    db_path = tmp_path / "isolated_factoryops.db"
    sop_dir = PROJECT_ROOT / "app" / "kb" / "docs"
    ensure_database_ready(db_path, sop_dir)
    return Settings(
        project_root=PROJECT_ROOT,
        db_path=db_path,
        sql_dir=PROJECT_ROOT / "app" / "sql",
        sop_dir=sop_dir,
        static_dir=PROJECT_ROOT / "app" / "static",
        host="127.0.0.1",
        port=8010,
        llm_base_url="",
        llm_model="",
        llm_api_key="",
        llm_timeout_seconds=10.0,
        sql_max_rows=200,
        sql_timeout_steps=200_000,
        rate_limit_rpm=600,
    )


@pytest.fixture()
def orchestrator(isolated_db_settings: Settings):
    from app.agent.orchestrator import AgentOrchestrator

    return AgentOrchestrator(isolated_db_settings)


def build_test_app(settings: Settings):
    """Build a FastAPI app bound to `settings`, supporting either `create_app` or module `app`."""
    import app.main as main_mod

    if hasattr(main_mod, "create_app") and callable(main_mod.create_app):
        return main_mod.create_app(settings)

    os.environ["FACTORYOPS_DB_PATH"] = str(settings.db_path)
    importlib.reload(main_mod)
    return main_mod.app


@pytest.fixture(scope="session")
def api_client(test_settings: Settings) -> Iterator[TestClient]:
    """FastAPI TestClient backed by the isolated test SQLite database."""
    app = build_test_app(test_settings)
    with TestClient(app) as client:
        yield client


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture(scope="session")
def live_server_url(seeded_db_path: Path) -> Iterator[str]:
    """Launch a real loopback uvicorn server for Playwright E2E tests."""
    port = _find_free_port()
    base_url = f"http://127.0.0.1:{port}"

    env = os.environ.copy()
    env["FACTORYOPS_DB_PATH"] = str(seeded_db_path)
    env["FACTORYOPS_HOST"] = "127.0.0.1"
    env["FACTORYOPS_PORT"] = str(port)
    # Empty values prevent dotenv from restoring a developer's live credentials.
    for key in ("LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"):
        env[key] = ""

    cmd = [
        sys.executable,
        "-m",
        "uvicorn",
        "app.main:app",
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--log-level",
        "warning",
    ]
    proc = subprocess.Popen(
        cmd,
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )

    deadline = time.monotonic() + 25.0
    healthy = False
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            stdout, stderr = proc.communicate(timeout=5)
            raise RuntimeError(
                f"Live uvicorn exited prematurely (code={proc.returncode}).\n"
                f"STDOUT:\n{stdout}\nSTDERR:\n{stderr}"
            )
        try:
            resp = httpx.get(f"{base_url}/health", timeout=1.5)
            if resp.status_code == 200:
                healthy = True
                break
        except httpx.HTTPError:
            time.sleep(0.25)

    if not healthy:
        proc.terminate()
        stdout, stderr = proc.communicate(timeout=5)
        raise RuntimeError(
            f"Live server failed to become healthy within 25s.\nSTDOUT:\n{stdout}\nSTDERR:\n{stderr}"
        )

    try:
        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
