"""Models router tests (task 5.7 / R-MODEL-01/02, O1)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from services.conversation import ConversationKey
from services.model_catalog import (
    ModelCatalogSnapshot,
    ModelGroup,
    ModelOption,
    OpenCodeModelCatalog,
)
from services.session_store import SessionStore
from services.settings_service import SettingsService
from tests.api.support import auth, build_client, fake_core


def _snapshot(*, degraded: bool = False, source: str = "http") -> ModelCatalogSnapshot:
    option = ModelOption(
        id="deepseek/deepseek-flash", provider="DeepSeek", label="Flash", is_default=True
    )
    return ModelCatalogSnapshot(
        options=(option,),
        groups=(ModelGroup(provider="DeepSeek", label="DeepSeek", options=(option,)),),
        source=source,
        degraded=degraded,
        fetched_at=datetime(2026, 5, 19, tzinfo=UTC),
    )


class FakeCatalog:
    def __init__(self, snapshot: ModelCatalogSnapshot) -> None:
        self._snapshot = snapshot

    async def list(self, cid: ConversationKey) -> ModelCatalogSnapshot:
        return self._snapshot


class FakeStore:
    """Minimal SessionStore double for the model write/read path."""

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}
        self.set_model_calls: list[tuple[Any, str]] = []

    async def set_model(self, cid: ConversationKey, model: str) -> None:
        self.settings["model"] = model
        self.set_model_calls.append((cid, model))

    async def get_model(self, cid: ConversationKey) -> str:
        return str(self.settings.get("model", "deepseek/deepseek-flash"))


def _core(snapshot: ModelCatalogSnapshot, store: FakeStore | None = None) -> Any:
    resolved_store = store if store is not None else FakeStore()
    catalog = FakeCatalog(snapshot)
    settings = SettingsService(
        cast(SessionStore, resolved_store),
        model_catalog=cast(OpenCodeModelCatalog, catalog),
    )
    return fake_core(model_catalog=catalog, settings_service=settings)


def test_list_models_returns_catalog(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(_snapshot()), tmp_path)
    with client:
        response = client.get("/v1/models", headers=auth(token))
    assert response.status_code == 200
    body = response.json()
    assert body["source"] == "http"
    assert body["options"][0]["id"] == "deepseek/deepseek-flash"
    assert body["fetched_at"].endswith("Z")


def test_select_model_resolves_alias_and_persists(tmp_path: Path) -> None:
    store = FakeStore()
    client, _store, token, _cid = build_client(_core(_snapshot(), store), tmp_path)
    with client:
        response = client.put(
            "/v1/models/current", json={"model": "flash"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"model": "deepseek/deepseek-flash"}
    assert store.settings["model"] == "deepseek/deepseek-flash"


def test_invalid_model_is_422_and_does_not_persist(tmp_path: Path) -> None:
    store = FakeStore()
    client, _store, token, _cid = build_client(_core(_snapshot(), store), tmp_path)
    with client:
        response = client.put(
            "/v1/models/current", json={"model": "nope/nope"}, headers=auth(token)
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_value"
    assert response.json()["error"]["kind"] == "settings"
    assert store.set_model_calls == []


def test_degraded_catalog_accepts_unknown_model(tmp_path: Path) -> None:
    store = FakeStore()
    snapshot = _snapshot(degraded=True, source="aliases")
    client, _store, token, _cid = build_client(_core(snapshot, store), tmp_path)
    with client:
        response = client.put(
            "/v1/models/current", json={"model": "custom/model"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert store.settings["model"] == "custom/model"
