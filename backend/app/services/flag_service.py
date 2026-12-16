from __future__ import annotations

import hashlib
import hmac

from app.schemas.lab import LabDefinition


def generate_session_flag(
    session_id: str, lab: LabDefinition, secret: str, reset_count: int = 0
) -> str:
    """Compute the deterministic per-session, per-reset-epoch HMAC flag."""
    message = f"{lab.metadata.id}:{session_id}:{reset_count}".encode("utf-8")
    digest = hmac.new(
        secret.encode("utf-8"), message, hashlib.sha256
    ).hexdigest()[: lab.flag.hmac_length]
    return lab.flag.template.replace("{hmac}", digest)


def verify_session_flag(
    submitted_flag: str,
    session_id: str,
    lab: LabDefinition,
    secret: str,
    reset_count: int = 0,
) -> bool:
    """Validate a submitted flag against the active reset epoch in constant time."""
    expected = generate_session_flag(session_id, lab, secret, reset_count=reset_count)
    return hmac.compare_digest(submitted_flag.strip(), expected)
