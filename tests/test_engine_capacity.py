"""Engine-capacity verdict plumbing (R-ENGINE-01/R-ENGINE-02).

The validation harness writes a JSON verdict; the composition root reads it and
caps the configured concurrency limit. These tests cover the parser/capper and
the composition wiring without ever starting the OpenCode server.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from services.composition import build_prompt_stack
from services.engine_capacity import (
    EngineCapacity,
    cap_limit,
    clamp_turns,
    load_engine_capacity,
    resolve_capacity_path,
    write_engine_capacity,
)

# ── Parser ────────────────────────────────────────────────────────────


def test_missing_verdict_is_none(tmp_path: Path) -> None:
    assert load_engine_capacity(tmp_path / "absent.json") is None


def test_unparseable_verdict_is_none(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")
    assert load_engine_capacity(path) is None


def test_non_object_verdict_is_none(tmp_path: Path) -> None:
    path = tmp_path / "list.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    assert load_engine_capacity(path) is None


@pytest.mark.parametrize("value", [0, 9, -1, True, "3", 3.5])
def test_out_of_range_or_wrong_type_is_none(tmp_path: Path, value: object) -> None:
    path = tmp_path / "bad_value.json"
    path.write_text(json.dumps({"supported_turns": value}), encoding="utf-8")
    assert load_engine_capacity(path) is None


def test_valid_verdict_is_read(tmp_path: Path) -> None:
    path = tmp_path / "ok.json"
    path.write_text(
        json.dumps(
            {
                "supported_turns": 2,
                "source": "engine_validation",
                "validated_at": "2026-12-05T00:00:00Z",
                "degraded": True,
            }
        ),
        encoding="utf-8",
    )
    verdict = load_engine_capacity(path)
    assert verdict == EngineCapacity(
        supported_turns=2,
        source="engine_validation",
        validated_at="2026-12-05T00:00:00Z",
        degraded=True,
    )


def test_write_then_load_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "engine_capacity.json"
    written = write_engine_capacity(
        path,
        supported_turns=99,
        source="engine_validation",
        validated_at="2026-12-05T00:00:00Z",
        degraded=True,
    )
    assert written.supported_turns == 8
    assert load_engine_capacity(path) == written


# ── Strict ``degraded`` coercion (SUGGESTION fix) ─────────────────────


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (False, False),
        (True, True),
        ("false", False),
        ("FALSE", False),
        ("true", True),
        ("True", True),
    ],
)
def test_degraded_accepts_bools_and_boolean_strings(
    tmp_path: Path, raw: object, expected: bool
) -> None:
    path = tmp_path / "cap.json"
    path.write_text(
        json.dumps({"supported_turns": 2, "degraded": raw}), encoding="utf-8"
    )
    verdict = load_engine_capacity(path)
    assert verdict is not None
    assert verdict.degraded is expected


def test_missing_degraded_defaults_to_false(tmp_path: Path) -> None:
    path = tmp_path / "cap.json"
    path.write_text(json.dumps({"supported_turns": 2}), encoding="utf-8")
    verdict = load_engine_capacity(path)
    assert verdict is not None
    assert verdict.degraded is False


@pytest.mark.parametrize("raw", ["maybe", "1", 1, 0, 1.5, None, [], {}])
def test_invalid_degraded_ignores_the_whole_verdict(
    tmp_path: Path, raw: object
) -> None:
    path = tmp_path / "cap.json"
    path.write_text(
        json.dumps({"supported_turns": 2, "degraded": raw}), encoding="utf-8"
    )
    # A non-bool/invalid ``degraded`` must NOT be truthy-coerced; the verdict is
    # treated as invalid so the configured limit stands.
    assert load_engine_capacity(path) is None


# ── Capper ────────────────────────────────────────────────────────────


def test_clamp_turns_bounds() -> None:
    assert clamp_turns(0) == 1
    assert clamp_turns(9) == 8
    assert clamp_turns(3) == 3


def test_cap_limit_without_verdict_keeps_configured() -> None:
    assert cap_limit(3, None) == (3, False)
    assert cap_limit(1, None) == (1, False)
    assert cap_limit(8, None) == (8, False)


def test_cap_limit_invalid_configured_uses_the_default() -> None:
    # The single shared normalizer maps out-of-range input to the default (3).
    assert cap_limit(99, None) == (3, False)
    assert cap_limit(0, None) == (3, False)


def test_cap_limit_lowers_only() -> None:
    capacity = EngineCapacity(supported_turns=1, degraded=True)
    assert cap_limit(3, capacity) == (1, True)


def test_cap_limit_never_raises_above_configured() -> None:
    capacity = EngineCapacity(supported_turns=8)
    assert cap_limit(2, capacity) == (2, False)


def test_relative_path_resolves_against_repo_root() -> None:
    resolved = resolve_capacity_path("data/engine_capacity.json")
    assert resolved.is_absolute()
    assert resolved.name == "engine_capacity.json"
    assert resolved.parent.name == "data"


# ── Composition wiring ───────────────────────────────────────────────


def test_composition_caps_limit_from_verdict(tmp_path: Path) -> None:
    sessions = tmp_path / "sessions.json"
    verdict = tmp_path / "engine_capacity.json"
    write_engine_capacity(
        verdict,
        supported_turns=1,
        source="engine_validation",
        validated_at="2026-12-05T00:00:00Z",
        degraded=True,
    )

    core = build_prompt_stack(
        sessions_path=sessions,
        engine_capacity_path=str(verdict),
    )

    assert core.prompt_service.parallel_enabled is True
    assert core.prompt_service.max_concurrent_turns == 1


def test_cli_ignores_the_verdict(tmp_path: Path) -> None:
    verdict = tmp_path / "engine_capacity.json"
    write_engine_capacity(
        verdict,
        supported_turns=8,
        source="engine_validation",
        validated_at="2026-12-05T00:00:00Z",
        degraded=False,
    )

    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        backend="cli",
        engine_capacity_path=str(verdict),
    )

    assert core.prompt_service.parallel_enabled is False
    assert core.prompt_service.max_concurrent_turns == 1
