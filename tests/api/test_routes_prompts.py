"""Prompt submission + lifecycle router tests (tasks 5.3 / 5.4)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from api.idempotency import IdempotencyStore
from services.conversation import ConversationKey
from services.frontend_gate import AllowAllGate
from services.prompt_service import ReconcileResult, SubmissionResult
from tests.api.support import auth, build_client, fake_core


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

    async def submit(
        self,
        cid: ConversationKey,
        text: str,
        view: object,
        *,
        gate: object = None,
        handler: str = "submit",
        background: bool = False,
    ) -> SubmissionResult:
        self.submit_calls.append(
            {
                "cid": cid,
                "text": text,
                "view": view,
                "gate": gate,
                "handler": handler,
                "background": background,
            }
        )
        return self.submit_result

    async def reconcile(self, cid: ConversationKey) -> ReconcileResult:
        return self.reconcile_result

    def cancel(self, cid: ConversationKey) -> bool:
        return self._cancel.pop(0) if self._cancel else False

    async def abort_active(self, cid: ConversationKey) -> bool:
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
    assert body["turn_id"].startswith("t-")
    assert body["status"] == "running"
    call = service.submit_calls[0]
    assert call["text"] == "hello"
    assert call["background"] is True
    assert call["handler"] == "api_prompt"
    assert isinstance(call["gate"], AllowAllGate)
    assert call["view"].source_label == "API"


def test_busy_returns_409_without_queueing(tmp_path: Path) -> None:
    service = FakePromptService(submit_result=SubmissionResult(accepted=False, busy=True))
    client, _store, token, _cid = build_client(_core(service), tmp_path)
    with client:
        response = client.post(
            "/v1/prompts", json={"text": "hello"}, headers=auth(token)
        )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "busy"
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
