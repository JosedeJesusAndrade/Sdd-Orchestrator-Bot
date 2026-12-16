"""The single concurrency-limit clamp is shared by every path (R-CONC-01).

Before this, ``core_config``, ``composition``, ``PromptService`` and
``engine_capacity`` each clamped the value slightly differently. These tests pin
that all four agree on the SAME effective value for the same input.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, cast

import pytest

import core_config
import services.composition as composition
from services.composition import build_prompt_stack
from services.concurrency import GlobalLimitPolicy, PerClientCapPolicy
from services.engine_capacity import cap_limit
from services.prompt_service import PromptService


def _expected(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= 8:
        return value
    return core_config.DEFAULT_MAX_CONCURRENT_TURNS


@pytest.mark.slow
@pytest.mark.parametrize("value", [0, 9, "x", 3, 1, 8])
def test_all_concurrency_limit_paths_agree(
    value: object, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    expected = _expected(value)

    # 1) core_config: the env parser / shared normalizer.
    assert core_config.normalize_max_concurrent_turns(value) == expected

    # 2) PromptService: the effective limit it exposes.
    service = PromptService(
        cast(Any, object()),
        cast(Any, object()),
        max_concurrent_turns=cast(Any, value),
    )
    assert service.max_concurrent_turns == expected

    # 3) engine_capacity: the capped configured limit.
    assert cap_limit(cast(Any, value), None)[0] == expected

    # 4) composition: the limit wired into the core graph.
    monkeypatch.setattr(composition, "API_MAX_CONCURRENT_TURNS", value)
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        engine_capacity_path="",
    )
    assert core.prompt_service.max_concurrent_turns == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, None),
        ("", None),
        ("  ", None),
        ("2", 2),
        ("1", 1),
        ("8", 8),
        (0, None),
        (9, None),
        (-3, None),
        ("9", None),
    ],
)
def test_normalize_per_client_max_turns_off_and_clamp(
    raw: object, expected: int | None
) -> None:
    assert core_config.normalize_per_client_max_turns(raw) == expected


def test_normalize_per_client_invalid_string_is_off_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config.normalize_per_client_max_turns("x") is None
    assert any(
        getattr(record, "event", "") == "config_invalid_default"
        for record in caplog.records
    )


def test_composition_defaults_the_sub_cap_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(composition, "API_PER_CLIENT_MAX_CONCURRENT_TURNS", None)
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        engine_capacity_path="",
    )

    assert isinstance(core.prompt_service._concurrency_policy, GlobalLimitPolicy)


def test_composition_wires_the_sub_cap_decorator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(composition, "API_PER_CLIENT_MAX_CONCURRENT_TURNS", 2)
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        engine_capacity_path="",
    )

    assert isinstance(core.prompt_service._concurrency_policy, PerClientCapPolicy)
