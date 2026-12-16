from __future__ import annotations

from sqlalchemy import Engine, text


def build_migrations(dialect_name: str) -> list[tuple[str, list[str]]]:
    """Build dialect-appropriate idempotent DDL migrations for SQLite and Postgres."""
    is_pg = dialect_name == "postgresql"
    ts_type = "TIMESTAMPTZ" if is_pg else "DATETIME"
    json_type = "JSONB" if is_pg else "TEXT"
    big_int = "BIGINT" if is_pg else "INTEGER"
    if_not_exists = " IF NOT EXISTS" if is_pg else ""

    return [
        (
            "001_create_sessions_table",
            [
                f"""
                CREATE TABLE IF NOT EXISTS sessions (
                    id VARCHAR(64) PRIMARY KEY,
                    owner_reference VARCHAR(128) NOT NULL,
                    lab_id VARCHAR(128) NOT NULL,
                    status VARCHAR(32) NOT NULL,
                    runtime_provider VARCHAR(32) NOT NULL,
                    runtime_project_id VARCHAR(128),
                    created_at {ts_type} NOT NULL,
                    provisioning_deadline_at {ts_type} NOT NULL,
                    started_at {ts_type},
                    expires_at {ts_type},
                    ended_at {ts_type},
                    cleanup_status VARCHAR(32) NOT NULL DEFAULT 'pending',
                    last_error TEXT,
                    sandbox_spec_json TEXT,
                    version INTEGER NOT NULL DEFAULT 1
                )
                """,
                "CREATE INDEX IF NOT EXISTS ix_sessions_owner_reference ON sessions (owner_reference)",
                "CREATE INDEX IF NOT EXISTS ix_sessions_lab_id ON sessions (lab_id)",
                "CREATE INDEX IF NOT EXISTS ix_sessions_status ON sessions (status)",
            ],
        ),
        (
            "002_add_owner_token_hash",
            [
                f"ALTER TABLE sessions ADD COLUMN{if_not_exists} owner_token_hash VARCHAR(128)",
            ],
        ),
        (
            "003_add_sim_state_json",
            [
                f"ALTER TABLE sessions ADD COLUMN{if_not_exists} sim_state_json {json_type}",
            ],
        ),
        (
            "004_add_flag_released_at",
            [
                f"ALTER TABLE sessions ADD COLUMN{if_not_exists} flag_released_at {ts_type}",
            ],
        ),
        (
            "005_create_rate_limits_table",
            [
                f"""
                CREATE TABLE IF NOT EXISTS rate_limits (
                    bucket_key VARCHAR(255) PRIMARY KEY,
                    window_start {big_int} NOT NULL,
                    count INTEGER NOT NULL DEFAULT 1
                )
                """,
            ],
        ),
        (
            "006_add_reset_count",
            [
                f"ALTER TABLE sessions ADD COLUMN{if_not_exists} reset_count INTEGER NOT NULL DEFAULT 0",
            ],
        ),
        (
            "007_add_sessions_expires_at_index",
            [
                "CREATE INDEX IF NOT EXISTS ix_sessions_expires_at ON sessions (expires_at)",
                "CREATE INDEX IF NOT EXISTS ix_sessions_status_expires_at ON sessions (status, expires_at)",
            ],
        ),
    ]


def run_migrations(engine: Engine) -> list[str]:
    """Apply pending schema migrations idempotently and return applied IDs."""
    is_pg = engine.dialect.name == "postgresql"
    ts_type = "TIMESTAMPTZ" if is_pg else "DATETIME"
    migrations = build_migrations(engine.dialect.name)
    applied_now: list[str] = []

    with engine.begin() as conn:
        conn.execute(
            text(
                f"""
                CREATE TABLE IF NOT EXISTS schema_migrations (
                    id VARCHAR(128) PRIMARY KEY,
                    applied_at {ts_type} DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        rows = conn.execute(text("SELECT id FROM schema_migrations")).fetchall()
        already_applied = {row[0] for row in rows}

        for migration_id, statements in migrations:
            if migration_id in already_applied:
                continue
            for stmt in statements:
                conn.execute(text(stmt))
            conn.execute(
                text("INSERT INTO schema_migrations (id) VALUES (:id)"),
                {"id": migration_id},
            )
            applied_now.append(migration_id)

    return applied_now
