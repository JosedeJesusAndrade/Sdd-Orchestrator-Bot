"""The single concurrency-limit clamp is shared by every path (R-CONC-01).

Before this, ``core_config``, ``composition``, ``PromptService`` and
``engine_capacity`` each clamped the value slightly differently. These tests pin
that all four agree on the SAME effective value for the same input.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, cast

import pytest

import core_config
import services.composition as composition
from services.composition import build_prompt_stack
from services.engine_capacity import cap_limit
from services.prompt_service import PromptService
from tests.conversation_keys import conv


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
def test_normalize_per_client_max_turns_off_and_clamp(raw: object, expected: int | None) -> None:
    assert core_config.normalize_per_client_max_turns(raw) == expected


def test_normalize_per_client_invalid_string_is_off_and_warns(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="opencode_bot"):
        assert core_config.normalize_per_client_max_turns("x") is None
    assert any(
        getattr(record, "event", "") == "config_invalid_default" for record in caplog.records
    )


class _Park:
    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.calls = 0

    async def execute(self, ctx: Any, prompt: str, view: Any) -> str:
        self.calls += 1
        await self.release.wait()
        return ""


def _park(service: PromptService, monkeypatch: pytest.MonkeyPatch) -> _Park:
    park = _Park()
    monkeypatch.setattr(service, "execute", park.execute)
    return park


async def _drain(service: PromptService, park: _Park) -> None:
    park.release.set()
    for _ in range(2000):
        if service.total_active_turns() == 0:
            return
        await asyncio.sleep(0)
    raise AssertionError("condition was never met")


async def test_composition_defaults_the_sub_cap_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(composition, "API_PER_CLIENT_MAX_CONCURRENT_TURNS", None)
    monkeypatch.setattr(composition, "API_MAX_CONCURRENT_TURNS", 5)
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        engine_capacity_path="",
    )
    park = _park(core.prompt_service, monkeypatch)
    cid = conv(1)
    assert core.prompt_service.max_concurrent_turns == 5

    # No per-client sub-cap: three sessions of the SAME client are admitted
    # (only the global ceiling applies).
    for name in ("s1", "s2", "s3"):
        await core.session_store.create_session(cid, name)
    for name in ("s1", "s2", "s3"):
        accepted = await core.prompt_service.submit(
            cid,
            name,
            "hola",
            object(),  # type: ignore[arg-type]
            background=True,
        )
        assert accepted.accepted is True
    await _drain(core.prompt_service, park)


async def test_composition_wires_the_sub_cap_decorator(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(composition, "API_PER_CLIENT_MAX_CONCURRENT_TURNS", 2)
    monkeypatch.setattr(composition, "API_MAX_CONCURRENT_TURNS", 5)
    core = build_prompt_stack(
        sessions_path=tmp_path / "sessions.json",
        engine_capacity_path="",
    )
    park = _park(core.prompt_service, monkeypatch)
    cid = conv(1)
    other_cid = conv(2)
    for name in ("s1", "s2", "s3"):
        await core.session_store.create_session(cid, name)
    await core.session_store.create_session(other_cid, "s1")

    for name in ("s1", "s2"):
        accepted = await core.prompt_service.submit(
            cid,
            name,
            "hola",
            object(),  # type: ignore[arg-type]
            background=True,
        )
        assert accepted.accepted is True

    # Same client over its sub-cap is rejected even though the global limit
    # still has room.
    rejected = await core.prompt_service.submit(
        cid,
        "s3",
        "hola",
        object(),  # type: ignore[arg-type]
        background=True,
    )
    assert rejected.accepted is False
    assert rejected.reason == "concurrency_limit"

    # Another client still uses the remainder of the global budget.
    other = await core.prompt_service.submit(
        other_cid,
        "s1",
        "hola",
        object(),  # type: ignore[arg-type]
        background=True,
    )
    assert other.accepted is True
    await _drain(core.prompt_service, park)
