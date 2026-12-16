from __future__ import annotations

import hmac
from datetime import timedelta
from typing import Optional

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel

from app.services.lab_runtime import LabRuntimeService

router = APIRouter(prefix="/internal", tags=["internal"])


class CleanupResponse(BaseModel):
    cleaned_count: int
    retention_seconds: int
    cutoff: str


def _extract_cron_token(request: Request) -> Optional[str]:
    auth = request.headers.get("authorization")
    if auth:
        parts = auth.strip().split(None, 1)
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1].strip():
            return parts[1].strip()
    x_secret = request.headers.get("x-cron-secret")
    if x_secret and x_secret.strip():
        return x_secret.strip()
    return None


@router.api_route("/cleanup", methods=["GET", "POST"], response_model=CleanupResponse)
async def cleanup_expired_sessions(request: Request) -> CleanupResponse:
    """Delete simulator state & capability token hashes for expired sessions beyond retention."""
    app_settings = request.app.state.settings
    expected_secret = getattr(app_settings, "cron_secret", None)
    if not expected_secret:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Cron cleanup secret is not configured.",
        )

    provided = _extract_cron_token(request)
    if not provided or not hmac.compare_digest(provided, expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized cron cleanup request.",
        )

    runtime: LabRuntimeService = request.app.state.runtime_service
    now = runtime.now()
    retention_seconds = int(getattr(app_settings, "cleanup_retention_seconds", 3600))
    cutoff = now - timedelta(seconds=retention_seconds)
    cleaned = runtime.repository.cleanup_expired_retention(cutoff, now=now)

    return CleanupResponse(
        cleaned_count=cleaned,
        retention_seconds=retention_seconds,
        cutoff=cutoff.isoformat(),
    )
