"""Settings from the environment; a local .env is read if present."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)

TENANT_RE = re.compile(r"[a-z][a-z0-9_]{0,62}")


@dataclass(frozen=True)
class Settings:
    database_url: str
    tenants_file: Path
    pool_max_size: int
    log_level: str


def get_settings() -> Settings:
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Copy .env.example to .env or export DATABASE_URL.")
    return Settings(
        database_url=url,
        tenants_file=Path(os.environ.get("TENANTS_FILE", ROOT / "seed" / "tenants.json")),
        pool_max_size=int(os.environ.get("DB_POOL_MAX_SIZE", "10")),
        log_level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    )


@lru_cache(maxsize=1)
def api_keys() -> dict[str, str]:
    """API key -> tenant id, from TENANTS_FILE."""
    path = Path(os.environ.get("TENANTS_FILE", ROOT / "seed" / "tenants.json"))
    keys = json.loads(path.read_text(encoding="utf-8"))
    for tenant in keys.values():
        if not isinstance(tenant, str) or not TENANT_RE.fullmatch(tenant):
            raise RuntimeError(f"{path}: invalid tenant id {tenant!r}")
    return dict(keys)
