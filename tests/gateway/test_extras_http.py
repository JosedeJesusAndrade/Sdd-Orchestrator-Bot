"""``HttpGateway`` Telegram extras over ``/v1`` + parity with ``InProcessGateway``.

The HTTP half drives the REAL FastAPI app over ``httpx.ASGITransport`` around a
fake core (with a chat-pinned token identity ``telegram:12345``); the in-process
half wraps the SAME fake core and identity. Extras must return equivalent DTOs
and map HTTP failures to the same typed ``GatewayError`` surface (R-TG-EXT-03,
R-TG-INV-03). MockTransport exercises envelope/error mapping without the app.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

import api.routers.extras as extras_module
from api.app import create_app
from api.tokens import TokenStore
from frontends.telegram.strings import TELEGRAM_STRINGS
from gateway.auth import static_token_provider
from gateway.errors import (
    GatewayAuthError,
    GatewayConflictError,
    GatewayError,
    GatewayForbiddenError,
    GatewayNotFoundError,
    GatewayUnavailableError,
    GatewayUnsupportedError,
    GatewayValidationError,
)
from gateway.http import HttpGateway
from gateway.in_process import InProcessGateway
from services.conversation import ConversationKey
from services.health_service import HealthSnapshot
from services.pull_request_service import (
    NothingToCommitError,
    PullRequestError,
    PullRequestResult,
)
from services.session_store import SessionStore
from services.workdir_service import WorkdirService
from tests.api.support import fake_core, make_settings

_IDENTITY = "telegram:12345"
_STRING_FIELDS = (
    "processing",
    "processing_elapsed",
    "cancelled",
    "completed",
    "completed_no_output",
    "error",
    "error_code",
    "error_code_no_output",
    "delivery_failed",
    "permission_not_accepted",
    "permission_not_accepted_notice",
    "new_session",
)


class _FakeTranscription:
    def __init__(self, result: str | None = "hola mundo") -> None:
        self.result = result
        self.calls: list[tuple[Any, str, bytes]] = []

    async def transcribe(self, file_path: str, key: Any = None) -> str | None:
        path = Path(file_path)
        self.calls.append((key, path.suffix, path.read_bytes()))
        return self.result


class _FakePullRequests:
    def __init__(
        self,
        *,
        result: PullRequestResult | None = None,
        error: Exception | None = None,
        branch_name: str = "feature/test-1234",
    ) -> None:
        self.result = result or PullRequestResult(
            branch="feature/test-abcd",
            title="T",
            url="https://github.com/acme/repo/pull/1",
            output="created",
        )
        self.error = error
        self.branch_name = branch_name

    def new_branch_name(self, title: str) -> str:
        return self.branch_name

    async def create(
        self,
        conversation_key: ConversationKey,
        title: str,
        *,
        branch_name: str | None = None,
    ) -> PullRequestResult:
        if self.error is not None:
            raise self.error
        return self.result


class _FakeHealth:
    async def snapshot(
        self, conversation_id: Any, *, connectivity_probe: Any = None
    ) -> HealthSnapshot:
        connected: bool | None = None
        bot_user = "?"
        if connectivity_probe is not None:
            try:
                me = await connectivity_probe.get_me()
                connected = True
                bot_user = str(me.get("username", "?"))
            except Exception:
                connected = False
                bot_user = "?"
        return HealthSnapshot(
            version="1.2.3",
            uptime_seconds=7,
            python="3.13",
            connected=connected,
            bot_user=bot_user,
            oc_session_count=2,
            workdir="C:/work",
            model="deepseek/deepseek-flash",
        )


class _SettingsStore:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(settings or {})

    async def get_chat_setting(
        self, conversation_id: Any, key: str, default: Any = None
    ) -> Any:
        return self.settings.get(key, default)

    async def set_chat_setting(
        self, conversation_id: Any, key: str, value: Any
    ) -> None:
        self.settings[key] = value


class _Probe:
    def __init__(self, username: str = "bot_tester", *, error: Exception | None = None) -> None:
        self.username = username
        self.error = error

    async def get_me(self) -> dict[str, Any]:
        if self.error is not None:
            raise self.error
        return {"username": self.username}


class _Env:
    def __init__(
        self,
        core: SimpleNamespace,
        app: Any,
        token: str,
        cid: ConversationKey,
        transcription: _FakeTranscription,
    ) -> None:
        self.core = core
        self.app = app
        self.token = token
        self.cid = cid
        self.transcription = transcription


def _project(root: Path, name: str) -> Path:
    project = root / name
    project.mkdir(parents=True)
    (project / ".git").mkdir()
    return project


def _build(
    tmp_path: Path,
    *,
    pull_requests: _FakePullRequests | None = None,
    transcription: _FakeTranscription | None = None,
) -> _Env:
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, _client_id = token_store.issue(identity=_IDENTITY)
    cid = ConversationKey(_IDENTITY)

    sessions_path = tmp_path / "sessions.json"
    sessions_path.write_text(
        json.dumps(
            {
                str(cid): {
                    "active": "chat-1",
                    "model": "deepseek/deepseek-flash",
                    "sessions": {
                        "chat-1": {
                            "id": "ses_live",
                            "title": "chat-1",
                            "created": "2026-05-19T00:00:00+00:00",
                            "last_used": None,
                            "prompt_count": 2,
                        }
                    },
                }
            }
        ),
        encoding="utf-8",
    )
    session_store = SessionStore(sessions_path)

    projects = tmp_path / "projects"
    projects.mkdir()
    _project(projects, "Alpha Project")
    beta = _project(projects, "beta")
    workdir = WorkdirService(_SettingsStore({"workdir": str(beta)}), root=projects)

    transcription_service = transcription or _FakeTranscription()
    pull_request_service = pull_requests or _FakePullRequests()
    core = fake_core(
        session_store=session_store,
        transcription_service=transcription_service,
        pull_request_service=pull_request_service,
        health_service=_FakeHealth(),
        workdir_service=workdir,
    )
    app = create_app(cast(Any, core), settings, token_store=token_store)
    return _Env(core, app, token, cid, transcription_service)


def _client(app: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )


async def test_http_extras_parity_with_in_process_gateway(tmp_path: Path) -> None:
    env = _build(tmp_path)
    probe = _Probe("bot_tester")
    async with _client(env.app) as client:
        http = HttpGateway(
            client, static_token_provider(env.token), connectivity_probe=probe
        )
        ip = InProcessGateway(
            cast(Any, env.core), env.cid, connectivity_probe=probe
        )

        assert (await http.health_probe()).model_dump() == (
            await ip.health_probe()
        ).model_dump()

        assert await http.new_branch_name("T") == await ip.new_branch_name("T")

        assert (await http.create_pull_request("T", "feature/x")).model_dump() == (
            await ip.create_pull_request("T", "feature/x")
        ).model_dump()

        assert await http.transcribe(b"audio-bytes", "note.ogg") == (
            await ip.transcribe(b"audio-bytes", "note.ogg")
        ) == "hola mundo"
        assert env.transcription.calls[-1][1] == ".ogg"

        assert await http.reset_active_session() == (
            await ip.reset_active_session()
        ) == "chat-1"

        assert (await http.wdir_list()).model_dump() == (
            await ip.wdir_list()
        ).model_dump()
        assert (await http.wdir_switch("alpha")).model_dump() == (
            await ip.wdir_switch("alpha")
        ).model_dump()


@pytest.mark.parametrize(
    "error",
    [
        NothingToCommitError("working tree clean"),
        PullRequestError("push", "push failed"),
    ],
)
async def test_pull_request_outcome_error_parity(
    tmp_path: Path, error: Exception
) -> None:
    env = _build(tmp_path, pull_requests=_FakePullRequests(error=error))
    async with _client(env.app) as client:
        http = HttpGateway(client, static_token_provider(env.token))
        ip = InProcessGateway(cast(Any, env.core), env.cid)
        assert (await http.create_pull_request("T", "feature/x")).model_dump() == (
            await ip.create_pull_request("T", "feature/x")
        ).model_dump()


async def test_health_probe_merges_local_probe_failure() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/health/snapshot"
        return httpx.Response(
            200,
            json={
                "version": "1.2.3",
                "uptime_seconds": 7,
                "python": "3.13",
                "connected": None,
                "bot_user": "?",
                "oc_session_count": 2,
                "workdir": "C:/work",
                "model": "deepseek/deepseek-flash",
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    ) as client:
        gateway = HttpGateway(
            client,
            static_token_provider("tok"),
            connectivity_probe=_Probe(error=RuntimeError("offline")),
        )
        snapshot = await gateway.health_probe()

    assert snapshot.connected is False
    assert snapshot.bot_user == "?"
    assert snapshot.workdir == "C:/work"


async def test_trigger_update_uses_injected_callback() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(500))
    calls: list[str] = []
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test"
    ) as client:
        gateway = HttpGateway(
            client,
            static_token_provider("tok"),
            update_trigger=lambda: calls.append("restart"),
        )
        await gateway.trigger_update()
        assert calls == ["restart"]

        without_callback = HttpGateway(client, static_token_provider("tok"))
        with pytest.raises(GatewayUnsupportedError):
            await without_callback.trigger_update()


async def test_submit_forwards_additive_copy_from_turn_view() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "turn_id": "turn_0123456789abcdef",
                "status": "running",
                "session": "default",
                "session_id": "ses_a",
            },
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    ) as client:
        gateway = HttpGateway(client, static_token_provider("tok"))
        view = SimpleNamespace(
            source_label="\U0001f4f1 Telegram", strings=TELEGRAM_STRINGS
        )
        response = await gateway.submit("hola", view=cast(Any, view))
        await gateway.submit("mundo")

    assert response.turn_id == "turn_0123456789abcdef"
    with_view = json.loads(captured[0].content)
    assert captured[0].headers["authorization"] == "Bearer tok"
    assert with_view["text"] == "hola"
    assert with_view["source_label"] == "\U0001f4f1 Telegram"
    assert with_view["strings"] == {
        name: getattr(TELEGRAM_STRINGS, name) for name in _STRING_FIELDS
    }

    without_view = json.loads(captured[1].content)
    assert set(without_view) == {"text", "session", "client_msg_id"}


async def test_extras_reject_invalid_bearer_with_typed_auth_error(
    tmp_path: Path,
) -> None:
    env = _build(tmp_path)
    async with _client(env.app) as client:
        gateway = HttpGateway(client, static_token_provider("not-a-token"))
        with pytest.raises(GatewayAuthError) as exc_info:
            await gateway.health_probe()

    assert exc_info.value.status == 401
    assert (exc_info.value.code, exc_info.value.kind) == ("unauthorized", "auth")


async def test_extras_validation_error_maps_to_invalid_request(tmp_path: Path) -> None:
    env = _build(tmp_path)
    async with _client(env.app) as client:
        gateway = HttpGateway(client, static_token_provider(env.token))
        with pytest.raises(GatewayValidationError) as exc_info:
            await gateway.new_branch_name("   ")

    assert exc_info.value.status == 422
    assert (exc_info.value.code, exc_info.value.kind) == (
        "invalid_request",
        "validation",
    )


async def test_extras_upload_too_large_maps_to_validation_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(extras_module, "MAX_TRANSCRIPTION_UPLOAD_BYTES", 4)
    env = _build(tmp_path)
    async with _client(env.app) as client:
        gateway = HttpGateway(client, static_token_provider(env.token))
        with pytest.raises(GatewayValidationError) as exc_info:
            await gateway.transcribe(b"12345")

    assert exc_info.value.status == 413
    assert (exc_info.value.code, exc_info.value.kind) == (
        "payload_too_large",
        "validation",
    )


@pytest.mark.parametrize(
    ("status", "envelope", "expected_type", "triple"),
    [
        (
            401,
            {"error": {"code": "unauthorized", "kind": "auth", "detail": "no"}},
            GatewayAuthError,
            ("unauthorized", "auth", None),
        ),
        (
            403,
            {"error": {"code": "forbidden", "kind": "workdir", "detail": "no"}},
            GatewayForbiddenError,
            ("forbidden", "workdir", None),
        ),
        (
            404,
            {"error": {"code": "not_found", "kind": "session", "detail": "missing"}},
            GatewayNotFoundError,
            ("not_found", "session", None),
        ),
        (
            409,
            {
                "error": {
                    "code": "busy",
                    "kind": "busy",
                    "reason": "session_busy",
                    "detail": "busy",
                }
            },
            GatewayConflictError,
            ("busy", "busy", "session_busy"),
        ),
        (
            413,
            {"error": {"code": "payload_too_large", "kind": "validation", "detail": "big"}},
            GatewayValidationError,
            ("payload_too_large", "validation", None),
        ),
        (
            422,
            {"error": {"code": "invalid_request", "kind": "validation", "detail": "bad"}},
            GatewayValidationError,
            ("invalid_request", "validation", None),
        ),
        (
            504,
            {"error": {"code": "timeout", "kind": "dependency", "detail": "slow"}},
            GatewayError,
            ("timeout", "dependency", None),
        ),
        (
            503,
            {"error": {"code": "service_unavailable", "kind": "dependency", "detail": "down"}},
            GatewayUnavailableError,
            ("service_unavailable", "dependency", None),
        ),
        (
            500,
            {"error": {"code": "internal_error", "kind": "internal", "detail": "boom"}},
            GatewayError,
            ("internal_error", "internal", None),
        ),
    ],
)
async def test_extras_http_error_envelope_maps_to_typed_errors(
    status: int,
    envelope: dict[str, object],
    expected_type: type[GatewayError],
    triple: tuple[str, str, str | None],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json=envelope)

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://test"
    ) as client:
        gateway = HttpGateway(client, static_token_provider("tok"))
        with pytest.raises(expected_type) as exc_info:
            await gateway.wdir_list()

    error = exc_info.value
    assert type(error) is expected_type
    assert (error.code, error.kind, error.reason) == triple
    assert error.status == status
