from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.config import settings
from app.schemas.lab import LabDetail, LabSummary
from app.services.lab_loader import LabLoaderError, get_lab_by_id, load_all_labs

router = APIRouter(prefix="/api/labs", tags=["labs"])

LAB_DETAIL_CACHE_CONTROL = (
    "public, max-age=300, s-maxage=3600, stale-while-revalidate=86400"
)


def _etag_matches(header_value: str | None, etag: str) -> bool:
    if not header_value:
        return False
    target = etag.strip()
    for part in header_value.split(","):
        candidate = part.strip()
        if candidate == "*" or candidate == target or candidate == f"W/{target}":
            return True
    return False


def get_labs_dir() -> Path:
    """Dependency returning configured labs directory."""
    return settings.labs_dir


@router.get("", response_model=list[LabSummary])
async def list_labs(
    response: Response,
    labs_dir: Path = Depends(get_labs_dir),
) -> list[LabSummary]:
    """List all valid lab definitions."""
    try:
        labs = load_all_labs(labs_dir)
    except LabLoaderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    response.headers["Cache-Control"] = LAB_DETAIL_CACHE_CONTROL
    return [
        LabSummary(
            id=lab.metadata.id,
            title=lab.metadata.title,
            category=lab.metadata.category,
            course=lab.metadata.course,
            difficulty=lab.metadata.difficulty,
            estimated_minutes=lab.metadata.estimated_minutes,
            objective=lab.metadata.objective,
            node_count=len(lab.nodes),
            task_count=len(lab.tasks),
        )
        for lab in labs.values()
    ]


@router.get("/{lab_id}", response_model=LabDetail)
@router.get("/{lab_id}/", response_model=LabDetail, include_in_schema=False)
async def get_lab(
    lab_id: str,
    request: Request,
    labs_dir: Path = Depends(get_labs_dir),
) -> Response:
    """Return full validated public lab definition with ETag & CDN cache headers."""
    try:
        lab = get_lab_by_id(labs_dir, lab_id)
    except LabLoaderError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if lab is None:
        raise HTTPException(status_code=404, detail=f"Lab '{lab_id}' not found")

    detail = LabDetail.from_definition(lab)
    body = detail.model_dump_json().encode("utf-8")
    etag = f'"{hashlib.sha256(body).hexdigest()[:24]}"'
    headers = {
        "Cache-Control": LAB_DETAIL_CACHE_CONTROL,
        "ETag": etag,
    }
    if _etag_matches(request.headers.get("if-none-match"), etag):
        return Response(status_code=304, headers=headers)
    return Response(content=body, media_type="application/json", headers=headers)
