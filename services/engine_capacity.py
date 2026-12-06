"""Persisted engine-capacity verdict (R-ENGINE-01/R-ENGINE-02).

The OpenCode engine is the real limit on how many turns can run in parallel.
``scripts/engine_validation.py`` measures that limit (a distinct concurrent
session count) and writes a small JSON verdict. The composition root reads it
when the app boots and CAPS the configured concurrency limit, so the bot never
advertises parallelism the engine cannot sustain.

A missing or invalid verdict means "not validated": the configured limit stands
untouched. A SKIP from the harness never writes a verdict, so it never lowers
the limit. The verdict can only LOWER the effective limit, never raise it past
``API_MAX_CONCURRENT_TURNS`` (and never past the valid 1-8 range).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from core_config import normalize_max_concurrent_turns
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

MIN_TURNS = 1
MAX_TURNS = 8


@dataclass(frozen=True)
class EngineCapacity:
    """A validated engine capacity verdict written by the harness."""

    supported_turns: int
    source: str = ""
    validated_at: str = ""
    #: True when the harness had to lower the requested parallelism.
    degraded: bool = False


#: Sync seam that hides the capacity-file read (R-PORT-03). Composition injects
#: a loader; the core only needs the resolved verdict (or ``None``).
EngineCapacitySource = Callable[[], "EngineCapacity | None"]


def clamp_turns(value: int) -> int:
    """Clamp a turn count into the valid ``1..8`` range."""
    return max(MIN_TURNS, min(MAX_TURNS, value))


def _parse_degraded(value: object) -> bool | None:
    """Parse ``degraded`` strictly: a real bool or ``"true"``/``"false"``.

    Returns ``None`` for anything else so the caller treats the verdict as
    invalid (ignore it + WARN) instead of truthy-coercing ``"false"``.
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered == "true":
            return True
        if lowered == "false":
            return False
    return None


def resolve_capacity_path(raw: str | Path) -> Path:
    """Resolve a capacity path; relative values resolve against the repo root."""
    path = Path(raw)
    if path.is_absolute():
        return path
    return Path(__file__).resolve().parents[1] / path


def load_engine_capacity(path: str | Path) -> EngineCapacity | None:
    """Read a capacity verdict, or ``None`` when it is missing/invalid.

    Never raises: callers run at boot time and a bad file must not break the
    app. An invalid payload is logged (``config_invalid_default``) and ignored.
    """
    resolved = Path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError:
        return None
    try:
        raw: object = json.loads(text)
    except (TypeError, ValueError):
        _warn_invalid_verdict(resolved, "unparseable JSON")
        return None
    if not isinstance(raw, dict):
        _warn_invalid_verdict(resolved, "expected a JSON object")
        return None

    data = cast(dict[str, Any], raw)
    value = data.get("supported_turns")
    if isinstance(value, bool) or not isinstance(value, int):
        _warn_invalid_verdict(resolved, "supported_turns is not an int")
        return None
    if not (MIN_TURNS <= value <= MAX_TURNS):
        _warn_invalid_verdict(resolved, f"supported_turns={value} out of range")
        return None

    source = data.get("source")
    validated_at = data.get("validated_at")
    degraded = _parse_degraded(data.get("degraded", False))
    if degraded is None:
        # A non-bool ``degraded`` is an invalid verdict: ignore the whole file so
        # the configured limit stands (never coerce "false" into a truthy value).
        _warn_invalid_verdict(resolved, f"degraded={data.get('degraded')!r} is not a bool")
        return None
    return EngineCapacity(
        supported_turns=value,
        source=source if isinstance(source, str) else "",
        validated_at=validated_at if isinstance(validated_at, str) else "",
        degraded=degraded,
    )


def write_engine_capacity(
    path: str | Path,
    supported_turns: int,
    *,
    source: str,
    validated_at: str,
    degraded: bool,
) -> EngineCapacity:
    """Persist a capacity verdict (creating parent dirs) and return it.

    The harness is the only caller. ``supported_turns`` is clamped defensively
    so an out-of-range measurement can never be written to disk.
    """
    resolved = resolve_capacity_path(path)
    verdict = EngineCapacity(
        supported_turns=clamp_turns(supported_turns),
        source=source,
        validated_at=validated_at,
        degraded=degraded,
    )
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "supported_turns": verdict.supported_turns,
        "source": verdict.source,
        "validated_at": verdict.validated_at,
        "degraded": verdict.degraded,
    }
    resolved.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return verdict


def cap_limit(
    configured: int,
    capacity: EngineCapacity | None,
) -> tuple[int, bool]:
    """Return ``(effective_limit, degraded)`` for a validated capacity.

    ``degraded`` is True only when a verdict lowers a valid configured limit.
    With no verdict the configured value is clamped into range and untouched.
    """
    capped = normalize_max_concurrent_turns(configured)
    if capacity is None:
        return capped, False
    effective = min(capped, clamp_turns(capacity.supported_turns))
    return effective, effective < capped


def _warn_invalid_verdict(path: Path, reason: str) -> None:
    logger.warning(
        "Invalid engine capacity verdict at %s (%s); ignoring it.",
        path,
        reason,
        extra={
            "event": "engine_capacity_invalid",
            "path": str(path),
            "reason": reason,
        },
    )
