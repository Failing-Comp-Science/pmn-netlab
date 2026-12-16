from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from app.schemas.lab import LabDefinition


class LabLoaderError(Exception):
    """Raised when a lab YAML file cannot be read or fails schema validation."""


_LAB_CACHE: dict[tuple[str, int, int], LabDefinition] = {}


def load_lab_file(path: Path) -> LabDefinition:
    """Load and validate a single lab.yaml file (cached by path, mtime, and size)."""
    if not path.is_file():
        raise LabLoaderError(f"Lab file not found: {path}")

    try:
        st = path.stat()
        cache_key = (str(path.resolve()), st.st_mtime_ns, st.st_size)
        cached = _LAB_CACHE.get(cache_key)
        if cached is not None:
            return cached
        raw_text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(raw_text)
    except (OSError, yaml.YAMLError) as exc:
        raise LabLoaderError(f"Failed to parse YAML in {path}: {exc}") from exc

    if not isinstance(data, dict):
        raise LabLoaderError(f"Lab file {path} must define a YAML mapping")

    try:
        lab = LabDefinition.model_validate(data)
    except ValidationError as exc:
        raise LabLoaderError(f"Invalid lab schema in {path}: {exc}") from exc

    _LAB_CACHE[cache_key] = lab
    return lab


def discover_lab_files(labs_dir: Path) -> list[Path]:
    """Return sorted lab.yaml / lab.yml paths inside subdirectories of labs_dir."""
    if not labs_dir.exists() or not labs_dir.is_dir():
        return []

    found: list[Path] = []
    for entry in sorted(labs_dir.iterdir()):
        if not entry.is_dir():
            continue
        for filename in ("lab.yaml", "lab.yml"):
            candidate = entry / filename
            if candidate.is_file():
                found.append(candidate)
                break
    return found


def load_all_labs(labs_dir: Path) -> dict[str, LabDefinition]:
    """Load and validate every lab under labs_dir, keyed by metadata.id."""
    labs: dict[str, LabDefinition] = {}
    for lab_path in discover_lab_files(labs_dir):
        lab = load_lab_file(lab_path)
        lab_id = lab.metadata.id
        if lab_id in labs:
            raise LabLoaderError(
                f"Duplicate lab id {lab_id!r} found in {lab_path}"
            )
        labs[lab_id] = lab
    return labs


def get_lab_by_id(labs_dir: Path, lab_id: str) -> LabDefinition | None:
    """Look up a single validated lab definition by metadata.id."""
    labs = load_all_labs(labs_dir)
    return labs.get(lab_id)
