"""Boundary-validation regressions (sdd-verify findings F1-F7).

Each test proves that erroneous client input is HARD-STOPPED at the API edge:
the request is rejected with the documented status/envelope AND the core service
is never invoked (no side effect, no persisted state).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from services.agent_sessions import Message
from services.conversation import ConversationKey
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.prompt_service import ReconcileResult, SubmissionResult
from services.session_store import SessionInfo
from services.workdir_contract import DirectoryEntry, DirectoryListing
from tests.api.support import auth, build_client, fake_core


class _SpyPromptService:
    def __init__(self) -> None:
        self.submit_calls: list[dict[str, Any]] = []

    async def submit(
        self,
        cid: ConversationKey,
        session_name: str,
        text: str,
        view: object,
        *,
        gate: object = None,
        handler: str = "submit",
        background: bool = False,
    ) -> SubmissionResult:
        self.submit_calls.append({"text": text, "cid": cid, "session": session_name})
        return SubmissionResult(accepted=True)

    async def reconcile(
        self, cid: ConversationKey, session_name: str
    ) -> ReconcileResult:
        return ReconcileResult()


class _SpySessionService:
    def __init__(self) -> None:
        self.create_calls: list[str] = []
        self.adopt_calls: list[tuple[str, str]] = []

    async def create(self, cid: ConversationKey, name: str) -> SessionInfo:
        self.create_calls.append(name)
        return SessionInfo(
            name=name,
            real_id=None,
            title=name,
            created="2026-05-19T00:00:00+00:00",
            last_used=None,
            prompt_count=0,
            is_active=True,
        )

    async def adopt(self, cid: ConversationKey, real_id: str, name: str) -> None:
        self.adopt_calls.append((real_id, name))


class _SpyConversationsService:
    def __init__(self) -> None:
        self.messages_calls: list[str] = []
        self.open_calls: list[str] = []

    async def messages(
        self,
        cid: ConversationKey,
        target: str,
        *,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        self.messages_calls.append(target)
        if target not in {"ses_abc", "chat-1"}:
            from services.session_store import SessionNotFoundError

            raise SessionNotFoundError(target)
        return []

    async def open(self, cid: ConversationKey, target: str, title: str) -> str:
        self.open_calls.append(target)
        if target not in {"ses_abc", "chat-1"}:
            from services.session_store import SessionNotFoundError

            raise SessionNotFoundError(target)
        return "chat-1"


class _SpySettingsService:
    def __init__(self) -> None:
        self.set_calls: list[tuple[str, object]] = []

    async def set(self, cid: ConversationKey, key: str, value: str) -> str | int:
        self.set_calls.append((key, value))
        return value


class _FakeWorkdirService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def list_dir(self, path: Path | str) -> DirectoryListing:
        self.calls.append(("list_dir", str(path)))
        return DirectoryListing(
            path=Path(str(path)),
            parent=None,
            entries=(),
            ancestors=(),
            is_git=False,
            is_writable=True,
        )

    async def ancestors(self, path: Path | str) -> tuple[Path, ...]:
        self.calls.append(("ancestors", str(path)))
        return (Path(str(path)),)

    async def delete(self, path: Path | str) -> DirectoryEntry:
        self.calls.append(("delete", str(path)))
        return DirectoryEntry(
            name=Path(str(path)).name,
            path=Path(str(path)),
            is_dir=True,
            is_git=False,
            is_symlink=False,
        )


class _FakeEffectiveWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


# ── F1: POST /v1/prompts rejects empty / whitespace-only text ───────────────


@pytest.mark.parametrize("text", ["", "   ", "\t\n "])
def test_blank_prompt_is_422_and_submit_not_called(text: str, tmp_path: Path) -> None:
    service = _SpyPromptService()
    client, _store, token, _cid = build_client(
        fake_core(prompt_service=service), tmp_path
    )
    with client:
        response = client.post("/v1/prompts", json={"text": text}, headers=auth(token))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    assert response.json()["error"]["kind"] == "validation"
    assert service.submit_calls == []


def test_prompt_text_is_stripped_before_submit(tmp_path: Path) -> None:
    service = _SpyPromptService()
    client, _store, token, _cid = build_client(
        fake_core(prompt_service=service), tmp_path
    )
    with client:
        response = client.post(
            "/v1/prompts", json={"text": "  hello  "}, headers=auth(token)
        )
    assert response.status_code == 202
    assert service.submit_calls[0]["text"] == "hello"


# ── F2: POST /v1/sessions rejects malformed names without persisting ────────


@pytest.mark.parametrize("name", ["", "bad name", "a/b", "..", "a" * 31])
def test_invalid_session_name_is_422_and_not_persisted(
    name: str, tmp_path: Path
) -> None:
    service = _SpySessionService()
    client, _store, token, _cid = build_client(
        fake_core(session_service=service), tmp_path
    )
    with client:
        response = client.post("/v1/sessions", json={"name": name}, headers=auth(token))
    assert response.status_code == 422
    assert response.json()["error"]["kind"] == "validation"
    assert service.create_calls == []


def test_valid_session_name_creates_exactly_once(tmp_path: Path) -> None:
    service = _SpySessionService()
    client, _store, token, _cid = build_client(
        fake_core(session_service=service), tmp_path
    )
    with client:
        response = client.post(
            "/v1/sessions", json={"name": "chat-3"}, headers=auth(token)
        )
    assert response.status_code == 201
    assert service.create_calls == ["chat-3"]


# ── F3: messages / adopt / open validate real_id (and adopt name) at edge ───


def test_messages_unknown_handle_is_404_via_service(tmp_path: Path) -> None:
    """Handle-vs-``ses_`` resolution lives in the service, which returns 404."""
    service = _SpyConversationsService()
    client, _store, token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.get(
            "/v1/conversations/NOT_A_SES_ID/messages", headers=auth(token)
        )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert service.messages_calls == ["NOT_A_SES_ID"]


def test_open_unknown_handle_is_404_via_service(tmp_path: Path) -> None:
    service = _SpyConversationsService()
    client, _store, token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.post(
            "/v1/conversations/NOT_A_SES_ID/open", headers=auth(token)
        )
    assert response.status_code == 404
    assert service.open_calls == ["NOT_A_SES_ID"]


def test_adopt_invalid_real_id_is_404_and_service_not_called(tmp_path: Path) -> None:
    service = _SpySessionService()
    client, _store, token, _cid = build_client(
        fake_core(session_service=service), tmp_path
    )
    with client:
        response = client.post(
            "/v1/sessions/adopt",
            json={"real_id": "NOT_A_SES_ID", "name": "beta"},
            headers=auth(token),
        )
    assert response.status_code == 404
    assert service.adopt_calls == []


def test_adopt_invalid_name_is_422_and_service_not_called(tmp_path: Path) -> None:
    service = _SpySessionService()
    client, _store, token, _cid = build_client(
        fake_core(session_service=service), tmp_path
    )
    with client:
        response = client.post(
            "/v1/sessions/adopt",
            json={"real_id": "ses_abc", "name": "bad name"},
            headers=auth(token),
        )
    assert response.status_code == 422
    assert service.adopt_calls == []


# ── F5: PUT /v1/settings/{key} rejects unknown keys before the service ──────


def test_unknown_settings_key_is_422_and_set_not_called(tmp_path: Path) -> None:
    service = _SpySettingsService()
    client, _store, token, _cid = build_client(
        fake_core(settings_service=service), tmp_path
    )
    with client:
        response = client.put(
            "/v1/settings/nonsense", json={"value": "x"}, headers=auth(token)
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_value"
    assert response.json()["error"]["kind"] == "settings"
    assert service.set_calls == []


# ── F6: POST /v1/pairing/exchange rejects malformed codes without a token ───


@pytest.mark.parametrize("code", ["", "zzzzzz", "abc", "12345g", "1234567"])
def test_malformed_pairing_code_is_401_without_token(code: str, tmp_path: Path) -> None:
    client, store, _token, _cid = build_client(fake_core(), tmp_path)
    before = len(store.list())
    with client:
        response = client.post("/v1/pairing/exchange", json={"code": code})
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert len(store.list()) == before


# ── F7: empty workdir path uses the default, never the process CWD ──────────


def test_empty_workdir_list_path_uses_default(tmp_path: Path) -> None:
    workdir = _FakeWorkdirService()
    core = fake_core(workdir_service=workdir, effective_workdir=_FakeEffectiveWorkdir())
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir/list?path=", headers=auth(token))
    assert response.status_code == 200
    expected = str(Path("C:/work"))
    assert workdir.calls == [("list_dir", expected)]
    assert workdir.calls[0][1] != str(Path.cwd())


def test_empty_workdir_ancestors_path_uses_default(tmp_path: Path) -> None:
    workdir = _FakeWorkdirService()
    core = fake_core(workdir_service=workdir, effective_workdir=_FakeEffectiveWorkdir())
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/v1/workdir/ancestors?path=", headers=auth(token))
    assert response.status_code == 200
    assert workdir.calls == [("ancestors", str(Path("C:/work")))]


def test_empty_workdir_delete_path_is_rejected_before_fs(tmp_path: Path) -> None:
    workdir = _FakeWorkdirService()
    core = fake_core(workdir_service=workdir, effective_workdir=_FakeEffectiveWorkdir())
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.delete("/v1/workdir?path=", headers=auth(token))
    assert response.status_code == 400
    assert response.json()["error"]["kind"] == "workdir"
    assert workdir.calls == []
