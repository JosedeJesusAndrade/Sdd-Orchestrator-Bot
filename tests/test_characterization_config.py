"""Characterization tests for ``/config`` (``handlers/commands.py``).

Pins key parsing (lowercased) and the mapping from ``SettingsService`` errors
to user messages, including the ``timeout`` bounds (1..86400). The validation
itself lives in ``SettingsService``; these tests drive it through the real
service wired to an in-memory store.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from core_config import DEFAULT_MODEL
from frontends.telegram.keys import telegram_key
from handlers.commands import config_command, help_command, model_command
from locales import get_strings
from services.session_store import SessionStore
from services.settings_service import SettingsService
from services.workdir_service import WorkdirService
from tests.handler_fakes import CHAT_ID, FakeMessage, gateway_container, make_context, make_update


class _FakeSettingsStore:
    """In-memory SessionStore double for settings only."""

    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(settings or {})
        self.set_calls: list[tuple[Any, str, Any]] = []

    async def get_all_chat_settings(self, conversation_id: Any) -> dict[str, Any]:
        return dict(self.settings)

    async def get_chat_setting(self, conversation_id: Any, key: str, default: Any = None) -> Any:
        return self.settings.get(key, default)

    async def set_chat_setting(self, conversation_id: Any, key: str, value: Any) -> None:
        self.settings[key] = value
        self.set_calls.append((conversation_id, key, value))

    async def get_model(self, conversation_id: Any) -> str:
        return cast(str, self.settings.get("model", DEFAULT_MODEL))

    async def set_model(self, conversation_id: Any, model: str) -> None:
        self.settings["model"] = model


async def _run(
    msg: FakeMessage,
    store: _FakeSettingsStore,
    args: list[str] | None,
    *,
    workdir_service: WorkdirService | None = None,
) -> None:
    service = SettingsService(
        cast(SessionStore, store),
        workdir_service=workdir_service,
    )
    container = gateway_container(
        SimpleNamespace(settings_service=service, session_store=store)
    )
    await config_command(make_update(msg), make_context(container, args=args))


# ── Listing / reading ───────────────────────────────────────────────────


async def test_no_args_lists_effective_settings() -> None:
    store = _FakeSettingsStore({"model": "m/x", "timeout": 42})
    msg = FakeMessage()

    await _run(msg, store, None)

    text = msg.reply_texts[-1]
    assert "modelo: `m/x`" in text
    assert "timeout: `42s`" in text
    assert "provider: `opencode`" in text
    assert "workdir:" in text


async def test_single_key_reads_the_current_value() -> None:
    store = _FakeSettingsStore({"timeout": 12})
    msg = FakeMessage()

    await _run(msg, store, ["timeout"])

    assert msg.reply_texts[-1] == "timeout = `12`"
    assert store.set_calls == []


# ── Writing ─────────────────────────────────────────────────────────────


async def test_sets_timeout_with_specific_confirmation() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["timeout", "500"])

    assert store.settings["timeout"] == 500
    assert "timeout → 500s" in msg.reply_texts[-1]


async def test_key_is_lowercased_before_lookup() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["MODEL", "pro"])

    assert store.settings["model"] == "deepseek/deepseek-v4-pro"
    assert "model → `deepseek/deepseek-v4-pro`" in msg.reply_texts[-1]


async def test_sets_workdir_through_the_single_writer(tmp_path: Path) -> None:
    """Deliberate F3 update: the production path injects ``WorkdirService``.

    The legacy direct-write fallback is gone, so this exercises the REAL
    behavior: a valid directory is persisted by ``WorkdirService.select``.
    """
    store = _FakeSettingsStore()
    home = tmp_path / "home"
    home.mkdir()
    project = home / "project"
    project.mkdir()
    msg = FakeMessage()

    await _run(
        msg,
        store,
        ["workdir", str(project)],
        workdir_service=WorkdirService(cast(Any, store), home=home),
    )

    assert store.settings["workdir"] == str(project.resolve())
    assert f"workdir → `{project.resolve()}`" in msg.reply_texts[-1]


@pytest.mark.parametrize(
    ("args", "copy_attr"),
    [
        (("elsewhere",), "CONFIG_INVALID_WORKDIR_OUTSIDE"),
        (("home/missing",), "CONFIG_INVALID_WORKDIR_NOT_FOUND"),
    ],
)
async def test_invalid_workdir_renders_its_specific_copy(
    tmp_path: Path, args: tuple[str, ...], copy_attr: str
) -> None:
    """F3: the typed failure kind picks the copy, not the timeout message."""
    store = _FakeSettingsStore()
    home = tmp_path / "home"
    home.mkdir()
    msg = FakeMessage()

    await _run(
        msg,
        store,
        ["workdir", str(tmp_path / args[0])],
        workdir_service=WorkdirService(cast(Any, store), home=home),
    )

    assert msg.reply_texts[-1] == getattr(get_strings(), copy_attr)
    assert msg.reply_texts[-1] != get_strings().CONFIG_INVALID_TIMEOUT
    assert store.set_calls == []
    assert "workdir" not in store.settings


async def test_sets_provider_with_generic_confirmation() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["provider", "opencode"])

    assert store.settings["provider"] == "opencode"
    assert "provider → `opencode`" in msg.reply_texts[-1]


@pytest.mark.parametrize("raw", ["1", "86400"])
async def test_accepts_timeout_at_the_bounds(raw: str) -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["timeout", raw])

    assert store.settings["timeout"] == int(raw)
    assert store.set_calls == [(telegram_key(CHAT_ID), "timeout", int(raw))]


@pytest.mark.parametrize("raw", ["0", "-5", "abc", "12.5", "86401", "999999"])
async def test_invalid_timeout_reports_and_does_not_persist(raw: str) -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["timeout", raw])

    assert msg.reply_texts[-1] == get_strings().CONFIG_INVALID_TIMEOUT
    assert store.set_calls == []
    assert "timeout" not in store.settings


async def test_unknown_key_reports_and_does_not_persist() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["theme", "dark"])

    assert get_strings().CONFIG_UNKNOWN_KEY.format(key="theme") == msg.reply_texts[-1]
    assert store.set_calls == []


# ── BUG 1 regression: /config model is the effective model ──────────────


async def test_config_model_changes_the_effective_model() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()

    await _run(msg, store, ["model", "pro"])

    resolved = "deepseek/deepseek-v4-pro"
    assert "model → `deepseek/deepseek-v4-pro`" in msg.reply_texts[-1]
    # Same accessor PromptService reads, so the next prompt uses the new model.
    assert await store.get_model(telegram_key(CHAT_ID)) == resolved

    listing = FakeMessage()
    await _run(listing, store, None)
    assert f"modelo: `{resolved}`" in listing.reply_texts[-1]


async def test_model_command_still_sets_the_effective_model() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()
    service = SettingsService(cast(SessionStore, store))
    container = gateway_container(SimpleNamespace(settings_service=service, session_store=store))

    await model_command(make_update(msg), make_context(container, args=["flash"]))

    resolved = "deepseek/deepseek-flash"
    assert await store.get_model(telegram_key(CHAT_ID)) == resolved
    assert f"`{resolved}`" in msg.reply_texts[-1]


# ── MD-06: dangling MiniMax aliases removed ─────────────────────────────


async def test_model_command_no_longer_resolves_m27() -> None:
    store = _FakeSettingsStore()
    msg = FakeMessage()
    service = SettingsService(cast(SessionStore, store))
    container = gateway_container(SimpleNamespace(settings_service=service, session_store=store))

    await model_command(make_update(msg), make_context(container, args=["m27"]))

    assert await store.get_model(telegram_key(CHAT_ID)) == "m27"


async def test_help_command_has_no_dangling_minimax_aliases() -> None:
    msg = FakeMessage()

    await help_command(make_update(msg), make_context(SimpleNamespace()))

    text = msg.reply_texts[-1]
    assert "m27" not in text
    assert "minimax-m27" not in text


def test_locale_help_text_has_no_dangling_minimax_aliases() -> None:
    assert "m27" not in get_strings().HELP_TEXT
