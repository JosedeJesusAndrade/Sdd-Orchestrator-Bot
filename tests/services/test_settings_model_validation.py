"""SettingsService model-catalog validation (O1).

Model-catalog membership must be enforced in the SERVICE (mirroring the existing
provider check), so every caller of ``SettingsService.set(cid, "model", ...)`` —
not just the API transport — gets the same rule.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from services.conversation import ConversationKey
from services.model_catalog import (
    ModelCatalogSnapshot,
    ModelGroup,
    ModelOption,
    OpenCodeModelCatalog,
)
from services.session_store import SessionStore
from services.settings_service import InvalidModelError, SettingsService
from tests.conversation_keys import conv


class FakeStore:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}
        self.set_model_calls: list[tuple[Any, str]] = []

    async def set_model(self, conversation_id: ConversationKey, model: str) -> None:
        self.settings["model"] = model
        self.set_model_calls.append((conversation_id, model))

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return str(self.settings.get("model", "deepseek/deepseek-flash"))


class FakeCatalog:
    def __init__(self, snapshot: ModelCatalogSnapshot) -> None:
        self._snapshot = snapshot

    async def list(self, conversation_id: ConversationKey) -> ModelCatalogSnapshot:
        return self._snapshot


def _snapshot(
    *, degraded: bool = False, ids: tuple[str, ...] = ("deepseek/deepseek-flash",)
) -> ModelCatalogSnapshot:
    options = tuple(
        ModelOption(id=item, provider=item.split("/")[0], label=item, is_default=False)
        for item in ids
    )
    groups = (ModelGroup(provider="DeepSeek", label="DeepSeek", options=options),)
    return ModelCatalogSnapshot(
        options=options,
        groups=groups,
        source="http",
        degraded=degraded,
        fetched_at=datetime(2026, 5, 19, tzinfo=UTC),
    )


def _service(store: FakeStore, catalog: FakeCatalog | None) -> SettingsService:
    return SettingsService(
        cast(SessionStore, store),
        model_catalog=cast(OpenCodeModelCatalog | None, catalog),
    )


async def test_known_model_is_resolved_and_persisted() -> None:
    store = FakeStore()
    service = _service(store, FakeCatalog(_snapshot()))

    stored = await service.set(conv(42), "model", "flash")

    assert stored == "deepseek/deepseek-flash"
    assert store.settings["model"] == "deepseek/deepseek-flash"


async def test_unknown_model_raises_and_does_not_persist() -> None:
    store = FakeStore()
    service = _service(store, FakeCatalog(_snapshot()))

    with pytest.raises(InvalidModelError):
        await service.set(conv(42), "model", "nope/nope")

    assert store.set_model_calls == []
    assert store.settings == {}


async def test_degraded_catalog_tolerates_unknown_model() -> None:
    store = FakeStore()
    service = _service(store, FakeCatalog(_snapshot(degraded=True)))

    stored = await service.set(conv(42), "model", "custom/model")

    assert stored == "custom/model"
    assert store.settings["model"] == "custom/model"


async def test_empty_catalog_tolerates_unknown_model() -> None:
    store = FakeStore()
    service = _service(store, FakeCatalog(_snapshot(ids=())))

    stored = await service.set(conv(42), "model", "custom/model")

    assert stored == "custom/model"


async def test_no_catalog_keeps_alias_resolution_only() -> None:
    store = FakeStore()
    service = _service(store, None)

    stored = await service.set(conv(42), "model", "custom/model")

    assert stored == "custom/model"
    assert store.settings["model"] == "custom/model"
