"""Response-model contracts for previously ad-hoc endpoints (O11/O15).

Each endpoint now declares a ``response_model`` and returns a typed DTO while
keeping the exact JSON shape clients already depend on.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from services.conversation import ConversationKey
from services.conversations_service import SidebarSnapshot
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.model_catalog import (
    ModelCatalogSnapshot,
    ModelGroup,
    ModelOption,
    OpenCodeModelCatalog,
)
from services.session_service import DeleteOutcome
from services.session_store import SessionStore
from services.settings_service import SettingsService
from tests.api.support import auth, build_client, fake_core


class _Conversations:
    async def list_conversations(self, cid: ConversationKey) -> list[Any]:
        return []

    async def sidebar(self, cid: ConversationKey) -> SidebarSnapshot:
        return SidebarSnapshot(
            sessions=[],
            active_real_id=None,
            workdir="C:/work",
            model="deepseek/deepseek-flash",
            profile_name="Tester",
            state="idle",
        )

    async def open(self, cid: ConversationKey, real_id: str, title: str) -> str:
        return "chat-9"


class _Sessions:
    async def adopt(self, cid: ConversationKey, real_id: str, name: str) -> None:
        return None

    async def delete(self, cid: ConversationKey, name: str) -> DeleteOutcome:
        return DeleteOutcome(deleted_name=name, opencode_kept=True, opencode_id="ses_a")


class _Workdir:
    def roots(self) -> tuple[Path, ...]:
        return (Path.home(),)

    async def recent(self, cid: ConversationKey) -> tuple[Path, ...]:
        return ()

    async def current(self, cid: ConversationKey) -> Path:
        return Path("C:/work")

    async def ancestors(self, path: Path | str) -> tuple[Path, ...]:
        return (Path("C:/"), Path("C:/work"))

    async def list_dir(self, path: Path | str) -> Any:
        raise AssertionError("not used by these endpoints")


class _EffectiveWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


class _Catalog:
    def __init__(self) -> None:
        option = ModelOption(
            id="deepseek/deepseek-flash", provider="DeepSeek", label="Flash", is_default=True
        )
        self._snapshot = ModelCatalogSnapshot(
            options=(option,),
            groups=(ModelGroup(provider="DeepSeek", label="DeepSeek", options=(option,)),),
            source="http",
            degraded=False,
            fetched_at=datetime(2026, 5, 19, tzinfo=UTC),
        )

    async def list(self, cid: ConversationKey) -> ModelCatalogSnapshot:
        return self._snapshot


class _Store:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}

    async def set_model(self, cid: ConversationKey, model: str) -> None:
        self.settings["model"] = model

    async def get_model(self, cid: ConversationKey) -> str:
        return str(self.settings.get("model", "deepseek/deepseek-flash"))


def _core() -> Any:
    catalog = _Catalog()
    return fake_core(
        conversations_service=_Conversations(),
        session_service=_Sessions(),
        workdir_service=_Workdir(),
        effective_workdir=_EffectiveWorkdir(),
        model_catalog=catalog,
        settings_service=SettingsService(
            cast(SessionStore, _Store()),
            model_catalog=cast(OpenCodeModelCatalog, catalog),
        ),
    )


def _assert_response_model(
    client: TestClient, path: str, method: str, ref_name: str
) -> None:
    """Assert the endpoint declares the expected DTO as its response model."""
    spec = cast(Any, client.app).openapi()
    operation = spec["paths"][path][method.lower()]
    content = operation["responses"]["200"]["content"]
    json_content = next(
        value for key, value in content.items() if key.startswith("application/json")
    )
    schema = json_content["schema"]
    assert schema.get("$ref", "").endswith(f"/{ref_name}"), (
        f"{method} {path} response model is {schema.get('$ref')!r}, "
        f"expected {ref_name}"
    )


def test_open_takes_title_in_body_and_returns_name(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post(
            "/v1/conversations/ses_a/open", json={"title": "Hello"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"name": "chat-9"}
    _assert_response_model(
        client, "/v1/conversations/{handle}/open", "POST", "OpenConversationResponse"
    )


def test_open_without_body_keeps_shape(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post("/v1/conversations/ses_a/open", headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {"name": "chat-9"}


def test_adopt_response_shape(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.post(
            "/v1/sessions/adopt",
            json={"real_id": "ses_a", "name": "beta"},
            headers=auth(token),
        )
    assert response.json() == {"adopted": True, "name": "beta", "real_id": "ses_a"}
    _assert_response_model(client, "/v1/sessions/adopt", "POST", "AdoptSessionResponse")


def test_delete_session_response_shape(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.delete("/v1/sessions/chat-1", headers=auth(token))
    assert response.json() == {
        "deleted_name": "chat-1",
        "opencode_kept": True,
        "opencode_id": "ses_a",
    }
    _assert_response_model(client, "/v1/sessions/{name}", "DELETE", "DeleteSessionResponse")


def test_ancestors_response_shape(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/workdir/ancestors", headers=auth(token))
    assert response.json() == {"ancestors": [str(Path("C:/")), str(Path("C:/work"))]}
    _assert_response_model(client, "/v1/workdir/ancestors", "GET", "AncestorsResponse")


def test_model_current_response_shape(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.put(
            "/v1/models/current", json={"model": "flash"}, headers=auth(token)
        )
    assert response.json() == {"model": "deepseek/deepseek-flash"}
    _assert_response_model(client, "/v1/models/current", "PUT", "ModelCurrentResponse")


def test_revoke_response_shape(tmp_path: Path) -> None:
    client, store, token, _cid = build_client(_core(), tmp_path)
    record = store.lookup(token)
    assert record is not None
    with client:
        response = client.post(
            "/v1/pairing/revoke", json={"client_id": record.client_id}
        )
    assert response.json() == {"revoked": True}
    _assert_response_model(client, "/v1/pairing/revoke", "POST", "RevokeResponse")


def test_sidebar_response_model_declared(tmp_path: Path) -> None:
    client, _store, token, _cid = build_client(_core(), tmp_path)
    with client:
        response = client.get("/v1/sidebar", headers=auth(token))
    assert response.status_code == 200
    assert set(response.json()) == {
        "sessions",
        "active_real_id",
        "active_name",
        "workdir",
        "model",
        "profile_name",
        "state",
    }
    _assert_response_model(client, "/v1/sidebar", "GET", "SidebarSnapshotOut")
