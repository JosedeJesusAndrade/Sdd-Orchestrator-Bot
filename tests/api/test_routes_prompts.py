"""Prompt submission + lifecycle router tests (tasks 5.3 / 5.4)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from api.app import create_app
from api.chat_view import API_STRINGS
from api.idempotency import IdempotencyStore
from api.keys import mint_conversation_key
from api.permission_presenter import SessionConvIndex
from api.sse import EventBroker
from api.tokens import TokenStore
from services.conversation import ConversationKey
from services.frontend_gate import AllowAllGate
from services.prompt_service import ReconcileResult, SubmissionResult
from services.session_service import SessionService
from services.session_store import SessionStore
from tests.api.support import auth, build_client, fake_core, make_settings


class FakePromptService:
    def __init__(
        self,
        submit_result: SubmissionResult | None = None,
        reconcile_result: ReconcileResult | None = None,
        cancel_results: list[bool] | None = None,
        abort_results: list[bool] | None = None,
    ) -> None:
        self.submit_result = submit_result or SubmissionResult(accepted=True)
        self.reconcile_result = reconcile_result or ReconcileResult()
        self._cancel = list(cancel_results or [])
        self._abort = list(abort_results or [])
        self.submit_calls: list[dict[str, Any]] = []
        self.reconcile_calls: list[str] = []
        self.cancel_calls: list[str] = []
        self.submit_hook: Any = None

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
        turn_id: str | None = None,
    ) -> SubmissionResult:
        self.submit_calls.append(
            {
                "cid": cid,
                "session": session_name,
                "text": text,
                "view": view,
                "gate": gate,
                "handler": handler,
                "background": background,
                "turn_id": turn_id,
            }
        )
        if self.submit_hook is not None:
            self.submit_hook()
        return self.submit_result

    async def reconcile(
        self, cid: ConversationKey, session_name: str
    ) -> ReconcileResult:
        self.reconcile_calls.append(session_name)
        return self.reconcile_result

    def cancel(self, cid: ConversationKey, session_name: str) -> bool:
        self.cancel_calls.append(session_name)
        return self._cancel.pop(0) if self._cancel else False

    async def abort_session(self, cid: ConversationKey, session_name: str) -> bool:
        return self._abort.pop(0) if self._abort else False


def _core(service: FakePromptService) -> Any:
    return fake_core(prompt_service=service)


def test_submit_returns_202_and_uses_background_submit(tmp_path: Path) -> None:
    service = FakePromptService()
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts", json={"text": "hello"}, headers=auth(token)
        )
    assert response.status_code == 202
    body = response.json()
    # The turn id uses the core's single format (W2), never a protocol-distinct
    # ``t-`` prefix.
    assert body["turn_id"].startswith("turn_")
    assert body["status"] == "running"
    assert body["session"] == "default"
    call = service.submit_calls[0]
    assert call["session"] == "default"
    assert call["text"] == "hello"
    assert call["background"] is True
    assert call["handler"] == "api_prompt"
    assert isinstance(call["gate"], AllowAllGate)
    assert call["view"].source_label == "API"
    assert call["view"].strings is API_STRINGS


def test_submit_passes_optional_copy_fields_to_view(tmp_path: Path) -> None:
    service = FakePromptService()
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    payload = {
        "text": "hello",
        "source_label": "\U0001f4f1 Telegram",
        "strings": {"cancelled": "cancelado", "new_session": "nueva sesi\u00f3n {name}"},
    }
    with client:
        response = client.post("/v1/prompts", json=payload, headers=auth(token))
    assert response.status_code == 202
    view = service.submit_calls[0]["view"]
    assert view.source_label == "\U0001f4f1 Telegram"
    assert view.strings.cancelled == "cancelado"
    assert view.strings.new_session == "nueva sesi\u00f3n {name}"
    assert view.strings.processing == API_STRINGS.processing


def test_busy_returns_409_without_queueing(tmp_path: Path) -> None:
    service = FakePromptService(submit_result=SubmissionResult(accepted=False, busy=True))
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts", json={"text": "hello"}, headers=auth(token)
        )
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "busy"
    # A busy result without an explicit reason defaults to same-session busy.
    assert error["reason"] == "session_busy"
    assert response.headers["retry-after"] == "1"
    assert len(service.submit_calls) == 1


def test_idempotent_retry_returns_same_turn(tmp_path: Path) -> None:
    service = FakePromptService()
    idempotency = IdempotencyStore(window=600.0)
    client, _store, token, _cid = build_client(
        _core(service), tmp_path, idempotency=idempotency
    )
    payload = {"text": "hello", "client_msg_id": "msg-1"}
    with client:
        first = client.post("/v1/prompts", json=payload, headers=auth(token))
        second = client.post("/v1/prompts", json=payload, headers=auth(token))
    assert first.status_code == second.status_code == 202
    assert first.json()["turn_id"] == second.json()["turn_id"]
    assert len(service.submit_calls) == 1
    assert len(idempotency) == 1
    assert service.submit_calls[0]["turn_id"] == first.json()["turn_id"]


def test_busy_with_client_msg_id_rolls_back_reservation(tmp_path: Path) -> None:
    service = FakePromptService(
        submit_result=SubmissionResult(
            accepted=False, busy=True, reason="session_busy"
        )
    )
    idempotency = IdempotencyStore(window=600.0)
    client, _store, token, _cid = build_client(
        _core(service), tmp_path, idempotency=idempotency
    )
    payload = {"text": "hello", "client_msg_id": "msg-busy"}
    with client:
        first = client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 409
        assert len(idempotency) == 0
        service.submit_result = SubmissionResult(accepted=True)
        retry = client.post("/v1/prompts", json=payload, headers=auth(token))
    assert retry.status_code == 202
    assert len(idempotency) == 1
    assert len(service.submit_calls) == 2


def test_forbidden_with_client_msg_id_rolls_back_reservation(tmp_path: Path) -> None:
    service = FakePromptService(
        submit_result=SubmissionResult(accepted=False, busy=False)
    )
    idempotency = IdempotencyStore(window=600.0)
    client, _store, token, _cid = build_client(
        _core(service), tmp_path, idempotency=idempotency
    )
    payload = {"text": "hello", "client_msg_id": "msg-denied"}
    with client:
        first = client.post("/v1/prompts", json=payload, headers=auth(token))
        assert first.status_code == 403
        assert len(idempotency) == 0
        service.submit_result = SubmissionResult(accepted=True)
        retry = client.post("/v1/prompts", json=payload, headers=auth(token))
    assert retry.status_code == 202
    assert len(idempotency) == 1
    assert len(service.submit_calls) == 2


def test_cancel_is_idempotent(tmp_path: Path) -> None:
    service = FakePromptService(cancel_results=[True, False], abort_results=[False, False])
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        first = client.post("/v1/prompts/cancel", headers=auth(token))
        second = client.post("/v1/prompts/cancel", headers=auth(token))
    assert first.status_code == second.status_code == 200
    assert first.json() == {"cancelled": True}
    assert second.json() == {"cancelled": False}


def test_state_is_server_derived_via_reconcile(tmp_path: Path) -> None:
    service = FakePromptService(
        reconcile_result=ReconcileResult(
            session_id="ses_a", server_status="busy", busy=True
        )
    )
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.get("/v1/prompts/state", headers=auth(token))
    assert response.status_code == 200
    assert response.json() == {
        "busy": True,
        "session_id": "ses_a",
        "server_status": "busy",
        "session": "default",
    }


def test_explicit_reconcile_reports_aborted_stale(tmp_path: Path) -> None:
    service = FakePromptService(
        reconcile_result=ReconcileResult(
            session_id="ses_a", server_status="idle", aborted_stale=True
        )
    )
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post("/v1/prompts/reconcile", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["aborted_stale"] is True
    assert response.json()["busy"] is False

def test_submit_with_session_returns_202_with_session(tmp_path: Path) -> None:
    service = FakePromptService()
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts", json={"text": "hola", "session": "chat-3"}, headers=auth(token)
        )
    assert response.status_code == 202
    assert response.json()["session"] == "chat-3"
    assert service.submit_calls[0]["session"] == "chat-3"


def test_state_by_session_targets_that_session(tmp_path: Path) -> None:
    service = FakePromptService(
        reconcile_result=ReconcileResult(session_id="ses_b", server_status="idle", busy=False)
    )
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.get("/v1/prompts/state?session=chat-2", headers=auth(token))
    assert response.status_code == 200
    assert response.json()["session"] == "chat-2"
    assert service.reconcile_calls[-1] == "chat-2"


def test_cancel_targets_the_requested_session(tmp_path: Path) -> None:
    service = FakePromptService(cancel_results=[True], abort_results=[False])
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts/cancel", json={"session": "chat-2"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert response.json() == {"cancelled": True}
    assert service.cancel_calls[-1] == "chat-2"


def test_reconcile_targets_the_requested_session(tmp_path: Path) -> None:
    service = FakePromptService(
        reconcile_result=ReconcileResult(session_id="ses_c", server_status="idle")
    )
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts/reconcile", json={"session": "chat-4"}, headers=auth(token)
        )
    assert response.status_code == 200
    assert service.reconcile_calls[-1] == "chat-4"


# -- F-P1: session validation/resolution in POST /v1/prompts ------------


def _client_with_sessions(
    tmp_path: Path,
    service: FakePromptService,
    *,
    index: SessionConvIndex | None = None,
) -> tuple[TestClient, str, ConversationKey, EventBroker]:
    """Build a client whose core exposes a REAL SessionService + SessionStore."""
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    cid = mint_conversation_key(client_id)
    store = SessionStore(tmp_path / "sessions.json")
    payload = {
        str(cid): {
            "active": "chat-1",
            "sessions": {
                "chat-1": {
                    "id": "ses_live",
                    "title": "chat-1",
                    "created": "2026-05-19T00:00:00+00:00",
                    "last_used": None,
                    "prompt_count": 0,
                }
            },
        }
    }
    (tmp_path / "sessions.json").write_text(json.dumps(payload), encoding="utf-8")
    broker = EventBroker()
    core = fake_core(
        prompt_service=service,
        session_store=store,
        session_service=SessionService(store),
    )
    app = create_app(
        cast(Any, core),
        settings,
        broker=broker,
        token_store=token_store,
        session_conv_index=index,
    )
    return TestClient(app), token, cid, broker


def test_submit_valid_session_runs_in_that_session(tmp_path: Path) -> None:
    service = FakePromptService()
    client, token, _cid, _broker = _client_with_sessions(tmp_path, service)

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "chat-1"},
            headers=auth(token),
        )

    assert response.status_code == 202
    assert response.json()["session"] == "chat-1"
    assert service.submit_calls[0]["session"] == "chat-1"
    assert service.submit_calls[0]["view"].session_name == "chat-1"


def test_submit_by_real_id_uses_the_canonical_handle(tmp_path: Path) -> None:
    service = FakePromptService()
    client, token, cid, broker = _client_with_sessions(tmp_path, service)

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "ses_live"},
            headers=auth(token),
        )
        assert response.status_code == 202
        assert response.json()["session"] == "chat-1"
        assert service.submit_calls[0]["session"] == "chat-1"
        assert service.submit_calls[0]["view"].session_name == "chat-1"

        # The SSE envelope carries the canonical handle, never the raw ses_ id.
        service.submit_calls[0]["view"].emit_text("hi")
        events = broker.sink_for(str(cid)).replay(0).events
        assert events
        assert events[-1].session_name == "chat-1"


def test_submit_draft_binds_created_session_id_without_clobber(
    tmp_path: Path,
) -> None:
    """A draft turn (result.session_id None) binds + indexes its created ses_."""
    service = FakePromptService(
        submit_result=SubmissionResult(accepted=True, session_id=None)
    )
    index = SessionConvIndex()
    observed: list[ConversationKey | None] = []
    client, token, cid, broker = _client_with_sessions(
        tmp_path, service, index=index
    )

    def _hook() -> None:
        view = service.submit_calls[0]["view"]
        view.bind_session_id("ses_created")
        observed.append(index.get("ses_created"))
        view.emit_text("hola")

    service.submit_hook = _hook

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "chat-1"},
            headers=auth(token),
        )

    assert response.status_code == 202
    view = service.submit_calls[0]["view"]
    assert view.session_id == "ses_created"
    assert observed == [cid]
    assert index.get("ses_created") == cid
    events = broker.sink_for(str(cid)).replay(0).events
    assert events[-1].session_id == "ses_created"


def test_submit_unknown_session_returns_404_and_starts_no_turn(tmp_path: Path) -> None:
    service = FakePromptService()
    client, token, _cid, _broker = _client_with_sessions(tmp_path, service)

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "chat-99"},
            headers=auth(token),
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert service.submit_calls == []


def test_submit_blank_session_returns_422_and_starts_no_turn(tmp_path: Path) -> None:
    service = FakePromptService()
    client, token, _cid, _broker = _client_with_sessions(tmp_path, service)

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "   "},
            headers=auth(token),
        )

    assert response.status_code == 422
    assert service.submit_calls == []


def test_submit_registers_resolved_real_id_before_submit(tmp_path: Path) -> None:
    """Closes the race: permissions emitted inside submit already route home."""
    service = FakePromptService()
    index = SessionConvIndex()
    observed: list[ConversationKey | None] = []
    service.submit_hook = lambda: observed.append(index.get("ses_live"))
    client, token, cid, _broker = _client_with_sessions(
        tmp_path, service, index=index
    )

    with client:
        response = client.post(
            "/v1/prompts",
            json={"text": "hola", "session": "chat-1"},
            headers=auth(token),
        )

    assert response.status_code == 202
    assert observed == [cid]
    assert index.get("ses_live") == cid
    assert service.submit_calls[0]["session"] == "chat-1"
