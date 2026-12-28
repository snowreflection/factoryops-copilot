"""Application configuration loaded strictly from environment or `.env`.

All data generated and served by this project is explicitly marked as synthetic
simulation data for portfolio demonstration and testing purposes.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(PROJECT_ROOT / ".env", override=False)


@dataclass(frozen=True)
class Settings:
    """Immutable runtime settings."""

    project_root: Path
    db_path: Path
    sql_dir: Path
    sop_dir: Path
    static_dir: Path
    host: str
    port: int
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    llm_timeout_seconds: float
    sql_max_rows: int = 200
    sql_timeout_steps: int = 200_000
    rate_limit_rpm: int = 600
    data_disclaimer: str = (
        "演示声明：本系统全部工厂、产线、设备、工单、停机、良率及维修 SOP 均为本地模拟"
        "资料（生产数据 seed=20261228，SOP 为独立示例），仅用于制造数字化分析与 Agent 工程展示，非真实企业生产数据。"
    )

    @property
    def llm_enabled(self) -> bool:
        return bool(self.llm_api_key and self.llm_base_url and self.llm_model)


def load_settings(db_path_override: Path | str | None = None) -> Settings:
    """Build settings from environment variables without hardcoding any secret."""
    raw_db = str(db_path_override) if db_path_override else os.getenv(
        "FACTORYOPS_DB_PATH", "runtime_data/factoryops-v2.db"
    )
    resolved_db = Path(raw_db)
    if not resolved_db.is_absolute():
        resolved_db = (PROJECT_ROOT / resolved_db).resolve()

    # Bind strictly to loopback by default (never 0.0.0.0) for local safety.
    host = os.getenv("FACTORYOPS_HOST", "127.0.0.1").strip() or "127.0.0.1"
    if host == "0.0.0.0":
        host = "127.0.0.1"

    try:
        port = int(os.getenv("FACTORYOPS_PORT", "8010"))
    except ValueError:
        port = 8010

    try:
        timeout = float(os.getenv("LLM_TIMEOUT_SECONDS", "25"))
    except ValueError:
        timeout = 25.0

    return Settings(
        project_root=PROJECT_ROOT,
        db_path=resolved_db,
        sql_dir=PROJECT_ROOT / "app" / "sql",
        sop_dir=PROJECT_ROOT / "app" / "kb" / "docs",
        static_dir=PROJECT_ROOT / "app" / "static",
        host=host,
        port=port,
        llm_base_url=os.getenv("LLM_BASE_URL", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "").strip(),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_timeout_seconds=timeout,
    )
