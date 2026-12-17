"""Opt-in end-to-end tests for the engine validation harness (RUN_ENGINE_HARNESS=1)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from tests.seam_support import PROJECT_ROOT

REAL_ENGINE_CAPACITY_PATH = PROJECT_ROOT / "data" / "engine_capacity.json"


def capacity_snapshot(path: Path) -> tuple[bool, str | None, int | None, int | None]:
    """Return a stable fingerprint for a capacity file, or a missing sentinel."""
    if not path.exists():
        return (False, None, None, None)
    stat = path.stat()
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return (True, digest, stat.st_size, stat.st_mtime_ns)
