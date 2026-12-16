"""Standalone deploy-time database migration runner.

Run explicitly against local SQLite or production/preview Postgres before
starting or deploying the API:

    cd backend && python -m scripts.migrate
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# Ensure `backend/` is on sys.path when invoked as `python scripts/migrate.py`
_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from app.config import Settings
from app.db.database import create_db_engine
from app.db.migrations import run_migrations


def main() -> int:
    # Prefer direct/non-pooling Postgres URL for DDL migrations when injected
    direct_url = (
        os.environ.get("NETLAB_MIGRATION_DATABASE_URL")
        or os.environ.get("POSTGRES_URL_NON_POOLING")
        or Settings().database_url
    )
    engine = create_db_engine(direct_url)
    try:
        applied = run_migrations(engine)
    finally:
        engine.dispose()

    if applied:
        print("Applied migrations:", ", ".join(applied))
    else:
        print("Schema already up to date (no pending migrations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
