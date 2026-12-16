from __future__ import annotations

import os
from pathlib import Path
from typing import Literal, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_LABS_DIR = Path(__file__).resolve().parents[2] / "labs"
_BACKEND_LABS_DIR = Path(__file__).resolve().parents[1] / "labs"
_DEFAULT_LABS_DIR = _BACKEND_LABS_DIR if _BACKEND_LABS_DIR.is_dir() else _REPO_LABS_DIR
_DEFAULT_IMAGES_DIR = Path(__file__).resolve().parents[2] / "docker" / "images"
_DEFAULT_RUNTIME_WORKDIR = Path("/tmp/netlab-sessions")
_DEFAULT_DB_PATH = Path(__file__).resolve().parents[1] / "netlab.db"

DEFAULT_DEV_HMAC_SECRET = "netlab-dev-hmac-secret-change-in-prod"


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    app_name: str = "NetLab API"
    app_version: str = "0.1.0"
    environment: str = "development"
    cors_origins: list[str] = ["http://localhost:5173", "http://127.0.0.1:5173"]
    cors_origin_regex: Optional[str] = None
    labs_dir: Path = _DEFAULT_LABS_DIR

    # Database persistence (NETLAB_DATABASE_URL -> POSTGRES_URL -> DATABASE_URL -> local SQLite)
    database_url: str = f"sqlite:///{_DEFAULT_DB_PATH}"

    # Logging
    log_level: str = "INFO"
    log_format: Literal["text", "json"] = "text"

    # Lab runtime settings
    runtime_driver: Literal["simulator", "dev_stub", "cml", "gns3", "containerlab"] = "simulator"
    max_concurrent_sessions: int = 10
    max_sessions_per_client: int = 6
    active_duration_seconds: int = 3600
    provisioning_timeout_seconds: int = 300
    session_reaper_interval_seconds: int = 15
    cleanup_retention_seconds: int = 3600
    runtime_workdir: Path = _DEFAULT_RUNTIME_WORKDIR
    containerlab_bin: str = "containerlab"
    images_dir: Path = _DEFAULT_IMAGES_DIR
    lab_pc_image: str = "netlab-lab-pc:0.1.0"
    pc_permitted_cidrs: list[str] = ["192.168.10.0/24", "192.168.20.0/24"]
    pc_ping_timeout_seconds: float = 5.0

    # Container resource limits (unused by simulator)
    container_cpu_limit_switch: float = 1.0
    container_memory_limit_switch: str = "1024m"
    container_cpu_limit_host: float = 0.25
    container_memory_limit_host: str = "128m"

    # Security, request limits, cron & rate limiting
    trust_proxy_headers: bool = False
    anon_cookie_secure: bool = False
    cron_secret: Optional[str] = None
    max_command_length: int = 512
    max_request_body_bytes: int = 16384
    rate_limit_enabled: bool = True
    rate_limit_session_create_per_minute: int = 10
    rate_limit_command_per_minute: int = 120
    rate_limit_flag_per_minute: int = 20
    rate_limit_api_per_minute: int = 120

    # Checker & flag settings
    flag_hmac_secret: str = DEFAULT_DEV_HMAC_SECRET

    model_config = SettingsConfigDict(
        env_prefix="NETLAB_",
        env_file=".env",
        extra="ignore",
    )

    @model_validator(mode="after")
    def _resolve_provider_injected_env(self) -> Settings:
        # Map Vercel Marketplace Postgres env vars when NETLAB_DATABASE_URL is not explicitly set
        if "NETLAB_DATABASE_URL" not in os.environ:
            injected_db = (
                os.environ.get("POSTGRES_URL")
                or os.environ.get("DATABASE_URL")
            )
            if injected_db and injected_db.strip():
                self.database_url = injected_db.strip()

        # Map Vercel's standard CRON_SECRET when NETLAB_CRON_SECRET is not explicitly set
        if not self.cron_secret:
            vercel_cron_secret = os.environ.get("CRON_SECRET")
            if vercel_cron_secret and vercel_cron_secret.strip():
                self.cron_secret = vercel_cron_secret.strip()

        return self


settings = Settings()
