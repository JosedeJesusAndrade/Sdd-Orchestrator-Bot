"""Characterization: v2 pure normalizers + OpenCodeServerClient contract.

P1 unit coverage for the v2 seams (messages, permissions, model refs) and the
``/api/*`` wire client: auth, health/version guard, session create/configure,
prompt busy handling, messages envelope, active map, interrupt, permission
list/reply, provider/model location encoding, error taxonomy, retries and SSE
framing. MockTransport only; no live server or network.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

import services.opencode_server.client as client_module
from services.opencode_server.client import OpenCodeServerClient
from services.opencode_server.errors import (
    OpenCodeAuthError,
    OpenCodeBusyError,
    OpenCodeLocationNotFoundError,
    OpenCodePermissionNotFoundError,
    OpenCodeRequestError,
    OpenCodeSessionNotFoundError,
    OpenCodeUnavailableError,
)
from services.opencode_v2.messages import MessagePayloadError, normalize_messages_payload
from services.opencode_v2.models import parse_model_ref
from services.opencode_v2.permissions import (
    decision_for_reply,
    permission_from_v2,
    reply_body,
)
from services.permissions import PermissionRequest
from services.prompt_service import _messages_from_server
from tests.characterization_fixtures import (
    V2_MESSAGE_PAYLOAD,
    V2_PERMISSION_REQUEST,
    V2_SESSION_ID,
)

Handler = Callable[[httpx.Request], httpx.Response]


@pytest.fixture
async def make_client(tmp_path: Path) -> AsyncIterator[Callable[..., OpenCodeServerClient]]:
    created: list[OpenCodeServerClient] = []

    def factory(
        handler: Handler,
        *,
        password: str = "secret",
        directory: str | Path | None = None,
    ) -> OpenCodeServerClient:
        client = OpenCodeServerClient(
            "http://127.0.0.1:4096",
            password,
            tmp_path / "work dir" if directory is None else directory,
            transport=httpx.MockTransport(handler),
        )
        created.append(client)
        return client

    yield factory

    for client in created:
        await client.close()


def _abs_posix(path: Path) -> str:
    return path.expanduser().resolve().as_posix()


def _json_body(request: httpx.Request) -> Any:
    return json.loads(request.content)


# ── Pure seams ─────────────────────────────────────────────────────────


def test_messages_normalize_visible_history_and_drop_noise() -> None:
    records = normalize_messages_payload(V2_MESSAGE_PAYLOAD)

    assert [record["info"]["role"] for record in records] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert [record["info"]["id"] for record in records] == [
        "msg_u1",
        "msg_a1",
        "msg_u2",
        "msg_a3",
    ]
    assert records[1]["parts"] == [
        {"type": "text", "text": "Uno"},
        {"type": "text", "text": "Dos"},
    ]
    assert records[3]["info"]["time"]["created"] == 0

    messages = _messages_from_server(records)
    assert [(message.role, message.text) for message in messages] == [
        ("user", "Pregunta"),
        ("assistant", "Uno\n\nDos"),
        ("user", "Seguimiento"),
        ("assistant", "Final"),
    ]
    assert messages[0].timestamp == 1_700_000_001_000
    assert messages[3].timestamp == 0


def test_messages_payload_errors_and_field_tolerance() -> None:
    payloads: tuple[object, ...] = (
        None,
        [],
        {},
        {"data": {}},
        {"data": ["not-an-object"]},
    )
    for payload in payloads:
        with pytest.raises(MessagePayloadError):
            normalize_messages_payload(payload)

    records = normalize_messages_payload(
        {
            "data": [
                {
                    "type": "assistant",
                    "id": 123,
                    "time": {"created": True},
                    "content": [{"type": "text", "text": "ok"}],
                },
                {"type": "assistant", "content": "not-a-list"},
                {"type": "user", "text": "   "},
            ]
        }
    )
    assert len(records) == 1
    assert records[0]["info"]["id"] == ""
    assert records[0]["info"]["time"]["created"] == 0


def test_permissions_mapping_full_minimal_and_invalid() -> None:
    mapped = permission_from_v2(V2_PERMISSION_REQUEST)
    assert mapped == PermissionRequest(
        id="per_1",
        session_id=V2_SESSION_ID,
        permission="bash",
        patterns=("rm",),
        metadata={"command": "rm"},
        always=("rm",),
        message_id="msg_a1",
        call_id="call_1",
        message="¿Permitir?",
    )

    fallback = permission_from_v2(
        {"id": "per_min", "action": "edit", "resources": ["*.py", 42]},
        session_id_fallback="ses_fallback",
    )
    assert fallback == PermissionRequest(
        id="per_min",
        session_id="ses_fallback",
        permission="edit",
        patterns=("*.py",),
        metadata={},
        always=(),
        message_id=None,
        call_id=None,
        message=None,
    )
    assert permission_from_v2("noise") is None
    assert permission_from_v2({"sessionID": "ses_1"}) is None


def test_permission_decisions_and_reply_body() -> None:
    assert decision_for_reply("once") == "once"
    assert decision_for_reply("always") == "always"
    assert decision_for_reply("reject") == "reject"
    with pytest.raises(ValueError):
        decision_for_reply("maybe")  # type: ignore[arg-type]

    assert reply_body("once", None) == {"decision": "once"}
    assert reply_body("reject", "no") == {"decision": "reject", "message": "no"}
    assert (
        PermissionRequest(
            id="p",
            session_id="",
            permission="",
            patterns=(),
            metadata={},
            always=(),
            message_id=None,
            call_id=None,
        ).message
        is None
    )


def test_parse_model_ref_grammar() -> None:
    assert parse_model_ref("deepseek/deepseek-flash") == {
        "providerID": "deepseek",
        "id": "deepseek-flash",
    }
    assert parse_model_ref("openrouter/vendor/model") == {
        "providerID": "openrouter",
        "id": "vendor/model",
    }
    assert parse_model_ref("deepseek/deepseek-v4-pro#high") == {
        "providerID": "deepseek",
        "id": "deepseek-v4-pro",
        "variant": "high",
    }
    assert parse_model_ref("deepseek/deepseek-v4-pro#") == {
        "providerID": "deepseek",
        "id": "deepseek-v4-pro",
    }
    for invalid in ("", "provider", "/model", "provider/", "/", "provider/#high", " /id"):
        with pytest.raises(ValueError, match="provider/model"):
            parse_model_ref(invalid)


# ── Client wire contract ───────────────────────────────────────────────


async def test_client_health_requires_authenticated_v2_json(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    expected_auth = "Basic " + base64.b64encode(b"opencode:secret").decode()
    captured: list[httpx.Request] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"version": "2.6.6"})

    ok = make_client(ok_handler)
    assert await ok.health() is True
    assert captured[0].url.path == "/api/info"
    assert captured[0].headers["Authorization"] == expected_auth
    assert dict(captured[0].url.params) == {}

    for response in (
        httpx.Response(200, text="<html>OpenCode</html>"),
        httpx.Response(200, json={"version": "1.19.1"}),
        httpx.Response(200, json={}),
        httpx.Response(200, text="not json"),
        httpx.Response(401),
        httpx.Response(404, json={"_tag": "SessionNotFound"}),
    ):
        bad = make_client(lambda _request, resp=response: resp)
        assert await bad.health() is False


async def test_client_health_logs_http_error_for_non_401_4xx(
    make_client: Callable[..., OpenCodeServerClient],
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = make_client(lambda _request: httpx.Response(404, json={"_tag": "SessionNotFound"}))
    with caplog.at_level(logging.WARNING):
        assert await client.health() is False
    records = [
        record.__dict__
        for record in caplog.records
        if record.__dict__.get("event") == "opencode_health_unsupported"
    ]
    assert len(records) == 1
    assert records[0]["reason"] == "http_error"
    assert records[0]["detail"] == "HTTP 404"


async def test_create_session_body_model_agent_id_and_directory(
    make_client: Callable[..., OpenCodeServerClient],
    tmp_path: Path,
) -> None:
    captured: list[httpx.Request] = []
    workdir = tmp_path / "with space" / "proj"

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"data": {"id": "ses_created"}})

    client = make_client(handler)
    session_id = await client.create_session(
        "título",
        directory=workdir,
        agent="build",
        model="deepseek/deepseek-flash#high",
        session_id="ses_fixed",
    )

    assert session_id == "ses_created"
    assert captured[0].method == "POST"
    assert captured[0].url.path == "/api/session"
    assert dict(captured[0].url.params) == {}
    assert _json_body(captured[0]) == {
        "title": "título",
        "location": {"directory": _abs_posix(workdir)},
        "agent": "build",
        "model": {
            "providerID": "deepseek",
            "id": "deepseek-flash",
            "variant": "high",
        },
        "id": "ses_fixed",
    }

    def explode(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("transport must not be called for invalid model")

    invalid = make_client(explode)
    with pytest.raises(ValueError):
        await invalid.create_session("x", model="sin-slash")


async def test_configure_session_noop_and_switch_only_on_difference(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    requests: list[httpx.Request] = []
    current: dict[str, Any] = {
        "data": {
            "id": "ses_1",
            "model": {"providerID": "deepseek", "id": "deepseek-flash", "variant": "high"},
            "agent": "build",
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(200, json=current)
        return httpx.Response(204)

    client = make_client(handler)
    await client.configure_session(
        "ses_1",
        model="deepseek/deepseek-flash#high",
        agent="build",
    )
    assert [request.method for request in requests] == ["GET"]
    assert requests[0].url.path == "/api/session/ses_1"
    assert dict(requests[0].url.params) == {}

    requests.clear()
    current["data"] = {
        "id": "ses_1",
        "model": {"providerID": "deepseek", "id": "deepseek-v4-pro"},
        "agent": "plan",
    }
    await client.configure_session(
        "ses_1",
        model="deepseek/deepseek-flash#high",
        agent="build",
    )
    assert [(request.method, request.url.path) for request in requests] == [
        ("GET", "/api/session/ses_1"),
        ("POST", "/api/session/ses_1/model"),
        ("POST", "/api/session/ses_1/agent"),
    ]
    assert _json_body(requests[1]) == {
        "model": {
            "providerID": "deepseek",
            "id": "deepseek-flash",
            "variant": "high",
        }
    }
    assert _json_body(requests[2]) == {"agent": "build"}

    requests.clear()
    current["data"] = {
        "id": "ses_1",
        "model": {"providerID": "deepseek", "id": "deepseek-flash", "variant": "default"},
        "agent": "general",
    }
    await client.configure_session(
        "ses_1",
        model="deepseek/deepseek-flash",
        agent="general",
    )
    assert [request.method for request in requests] == ["GET"]


async def test_configure_session_validates_and_fails_before_switching(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    def explode(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("transport must not be called for invalid model")

    client = make_client(explode)
    with pytest.raises(ValueError):
        await client.configure_session("ses_1", model="bad", agent="build")

    def not_found(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"_tag": "SessionNotFound", "message": "missing"})

    missing = make_client(not_found)
    with pytest.raises(OpenCodeSessionNotFoundError):
        await missing.configure_session("ses_1", model="deepseek/deepseek-flash")

    calls: list[str] = []

    def switch_fails(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.method} {request.url.path}")
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "data": {
                        "id": "ses_1",
                        "model": {"providerID": "other", "id": "other"},
                        "agent": "plan",
                    }
                },
            )
        return httpx.Response(400, json={"_tag": "InvalidRequest", "message": "bad"})

    failing = make_client(switch_fails)
    with pytest.raises(OpenCodeRequestError):
        await failing.configure_session("ses_1", model="deepseek/deepseek-flash", agent="build")
    assert calls == ["GET /api/session/ses_1", "POST /api/session/ses_1/model"]


async def test_send_prompt_409_busy_and_body_has_only_text(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(409, json={"_tag": "SessionBusy", "message": "sesión ocupada"})

    client = make_client(handler)
    with pytest.raises(OpenCodeBusyError) as exc_info:
        await client.send_prompt("ses_1", "hola", model="deepseek/deepseek-flash", agent="build")

    assert len(requests) == 1
    assert requests[0].url.path == "/api/session/ses_1/prompt"
    assert _json_body(requests[0]) == {"text": "hola"}
    exc = exc_info.value
    assert exc.status_code == 409
    assert exc.error_tag == "SessionBusy"
    assert exc.message == "sesión ocupada"


async def test_get_messages_limit_clamp_order_and_cursor(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    params_seen: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        params_seen.append(dict(request.url.params))
        return httpx.Response(200, json={"data": [], "cursor": {"next": None}})

    client = make_client(handler)
    await client.get_messages("ses_1", limit=0)
    await client.get_messages("ses_1", limit=999, order="desc")
    await client.get_messages("ses_1", limit=10, order="desc", cursor="cur_1")

    assert params_seen == [
        {"limit": "1", "order": "asc"},
        {"limit": "200", "order": "desc"},
        {"limit": "10", "cursor": "cur_1"},
    ]


async def test_list_permissions_session_and_global_location(
    make_client: Callable[..., OpenCodeServerClient],
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []
    workdir = tmp_path / "with space" / "proj"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/permission"):
            return httpx.Response(
                200,
                json={"data": [V2_PERMISSION_REQUEST]},
            )
        return httpx.Response(
            200,
            json={
                "location": {"directory": _abs_posix(workdir)},
                "data": [
                    "noise",
                    {
                        "id": "per_global",
                        "action": "bash",
                        "resources": ["ls"],
                    },
                ],
            },
        )

    client = make_client(handler)
    session_requests = await client.list_permissions(session_id="ses_1")
    assert session_requests[0].message == "¿Permitir?"
    assert requests[0].url.path == "/api/session/ses_1/permission"
    assert dict(requests[0].url.params) == {}

    global_requests = await client.list_permissions(directory=workdir)
    assert len(global_requests) == 1
    assert global_requests[0].id == "per_global"
    assert global_requests[0].session_id == ""
    assert requests[1].url.path == "/api/permission/request"
    assert requests[1].url.params.get("location[directory]") == _abs_posix(workdir)
    assert "directory" not in requests[1].url.params


async def test_reply_permission_outcomes_and_no_retry(
    make_client: Callable[..., OpenCodeServerClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client_module, "_RETRY_DELAYS", (0.0, 0.0))
    requests: list[httpx.Request] = []
    responses: list[httpx.Response] = [httpx.Response(204)]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return responses.pop(0)

    client = make_client(handler)
    assert (
        await client.reply_permission("per_1", "always", message="ok", session_id="ses_1") is True
    )
    assert requests[-1].url.path == "/api/session/ses_1/permission/per_1/reply"
    assert _json_body(requests[-1]) == {"decision": "always", "message": "ok"}

    for response, expected in (
        (httpx.Response(200, json=True), True),
        (httpx.Response(200, json={"ok": True}), False),
        (httpx.Response(200, text="not-json"), False),
        (httpx.Response(400, json={"_tag": "InvalidRequest"}), False),
        (httpx.Response(404, json={"_tag": "PermissionNotFound"}), False),
        (httpx.Response(409, json={"_tag": "Conflict"}), False),
    ):
        responses.append(response)
        calls_before = len(requests)
        assert await client.reply_permission("per_1", "once", session_id="ses_1") is expected
        assert len(requests) == calls_before + 1

    responses.append(httpx.Response(401))
    with pytest.raises(OpenCodeAuthError):
        await client.reply_permission("per_1", "once", session_id="ses_1")

    responses.append(httpx.Response(500))
    with pytest.raises(OpenCodeUnavailableError):
        await client.reply_permission("per_1", "once", session_id="ses_1")

    no_session = make_client(lambda _request: (_ for _ in ()).throw(AssertionError("no HTTP")))
    assert await no_session.reply_permission("per_1", "once") is False


async def test_list_providers_split_endpoints_and_location_encoding(
    make_client: Callable[..., OpenCodeServerClient],
    tmp_path: Path,
) -> None:
    requests: list[httpx.Request] = []
    workdir = tmp_path / "with space" / "proj"

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/provider":
            return httpx.Response(
                200, json={"location": {"directory": "x"}, "data": [{"id": "deepseek"}]}
            )
        assert request.url.path == "/api/model"
        return httpx.Response(
            200,
            json={
                "location": {"directory": "x"},
                "data": [{"id": "m1", "modelID": "deepseek-flash", "providerID": "deepseek"}],
            },
        )

    client = make_client(handler)
    payload = await client.list_providers(directory=workdir)
    assert payload == {
        "providers": [{"id": "deepseek"}],
        "models": [{"id": "m1", "modelID": "deepseek-flash", "providerID": "deepseek"}],
    }
    assert [request.url.path for request in requests] == ["/api/provider", "/api/model"]
    assert requests[0].url.params.get("location[directory]") == _abs_posix(workdir)
    assert requests[0].url.params.get("types") is None
    assert requests[1].url.params.get("location[directory]") == _abs_posix(workdir)
    assert requests[1].url.params.get("types") == "chat"
    for request in requests:
        assert "directory" not in request.url.params


async def test_list_providers_rejects_envelopes_without_location_or_data_list(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    bad_payloads: tuple[object, ...] = (
        {"data": []},
        {"location": "not-an-object", "data": []},
        {"location": {"directory": "x"}, "data": {}},
    )
    for body in bad_payloads:
        client = make_client(lambda _request, payload=body: httpx.Response(200, json=payload))
        with pytest.raises(OpenCodeUnavailableError):
            await client.list_providers()

    def model_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/provider":
            return httpx.Response(200, json={"location": {"directory": "x"}, "data": []})
        return httpx.Response(200, json={"location": {"directory": "x"}, "data": {}})

    client = make_client(model_handler)
    with pytest.raises(OpenCodeUnavailableError):
        await client.list_providers()


async def test_error_taxonomy_maps_tags_and_statuses(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    cases: list[tuple[httpx.Response, type[Exception], str | None]] = [
        (
            httpx.Response(404, json={"_tag": "SessionNotFound", "message": "no"}),
            OpenCodeSessionNotFoundError,
            "SessionNotFound",
        ),
        (
            httpx.Response(404, json={"_tag": "LocationNotFound", "message": "no"}),
            OpenCodeLocationNotFoundError,
            "LocationNotFound",
        ),
        (
            httpx.Response(404, json={"_tag": "PermissionNotFound", "message": "no"}),
            OpenCodePermissionNotFoundError,
            "PermissionNotFound",
        ),
        (
            httpx.Response(404, json={"_tag": "LocationNotFoundError", "message": "no"}),
            OpenCodeLocationNotFoundError,
            "LocationNotFoundError",
        ),
        (
            httpx.Response(404, json={"_tag": "PermissionNotFoundError", "message": "no"}),
            OpenCodePermissionNotFoundError,
            "PermissionNotFoundError",
        ),
        (
            httpx.Response(409, json={"_tag": "Conflict", "message": "busy"}),
            OpenCodeBusyError,
            "Conflict",
        ),
        (
            httpx.Response(400, json={"_tag": "InvalidRequest", "message": "bad"}),
            OpenCodeRequestError,
            "InvalidRequest",
        ),
    ]
    for response, error_type, expected_tag in cases:
        client = make_client(lambda _request, resp=response: resp)
        with pytest.raises(error_type) as exc_info:
            await client.get_messages("ses_1")
        assert isinstance(exc_info.value, OpenCodeRequestError)
        assert exc_info.value.error_tag == expected_tag


async def test_get_503_retries_and_400_does_not(
    make_client: Callable[..., OpenCodeServerClient],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(client_module, "_RETRY_DELAYS", (0.0, 0.0))
    calls: list[int] = []

    def transient(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) < 3:
            return httpx.Response(503, json={"_tag": "ServiceUnavailable", "message": "loading"})
        return httpx.Response(200, json={"data": []})

    client = make_client(transient)
    assert await client.get_messages("ses_1") == []
    assert len(calls) == 3

    calls.clear()

    def teapot(_request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(400, json={"_tag": "InvalidCursor", "message": "bad"})

    bad = make_client(teapot)
    with pytest.raises(OpenCodeRequestError) as exc_info:
        await bad.get_messages("ses_1", cursor="bad")
    assert len(calls) == 1
    assert exc_info.value.error_tag == "InvalidCursor"


async def test_abort_interrupt_wire_and_status_404(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/session/active":
            return httpx.Response(404)
        return httpx.Response(200, json={"interrupted": True})

    client = make_client(handler)
    assert await client.abort("ses_1") is True
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/api/session/ses_1/interrupt"
    assert requests[0].url.params.get("resume") == "false"
    assert await client.get_session_status("ses_1") is None

    malformed = make_client(lambda _request: httpx.Response(200, json={"interrupted": "yes"}))
    assert await malformed.abort("ses_1") is False
    not_404 = make_client(lambda _request: httpx.Response(400))
    with pytest.raises(OpenCodeRequestError):
        await not_404.abort("ses_1")


async def test_stream_events_auth_and_connect_error_are_typed(
    make_client: Callable[..., OpenCodeServerClient],
) -> None:
    unauthorized = make_client(lambda _request: httpx.Response(401))

    async def consume(client: OpenCodeServerClient) -> None:
        async for _event in client.stream_events():
            pass

    with pytest.raises(OpenCodeAuthError):
        await consume(unauthorized)

    def connect_fails(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    offline = make_client(connect_fails)
    with pytest.raises(OpenCodeUnavailableError) as exc_info:
        await consume(offline)
    assert exc_info.value.retryable is True
