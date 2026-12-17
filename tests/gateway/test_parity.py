"""Parity: ``InProcessGateway`` and ``HttpGateway`` return the same DTOs/errors.

The HTTP half drives the REAL FastAPI app over ``httpx.ASGITransport`` around a
fake core; the in-process half wraps the SAME fake core with an identity that
matches the issued token (``api:{client_id}``). For each capability the two
adapters must return equivalent DTOs, and for the same rejection the same
``code``/``reason`` (R-GW-03 / R-GW-04 / R-PARITY-01).

No bot, no Flet, no network.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import httpx
import pytest

from api.app import create_app
from api.tokens import TokenStore
from frontends.telegram.strings import TELEGRAM_STRINGS
from gateway.auth import static_token_provider
from gateway.errors import (
    GatewayConflictError,
    GatewayNotFoundError,
    GatewayUnsupportedError,
)
from gateway.http import HttpGateway
from gateway.in_process import InProcessGateway
from services.agent_sessions import ConversationSummary, Message, MessagePart
from services.conversation import ConversationKey
from services.conversations_service import SidebarSnapshot
from services.effective_workdir import WorkdirResolution, WorkdirSource
from services.health_service import HealthSnapshot
from services.model_catalog import ModelCatalogSnapshot, ModelGroup, ModelOption
from services.prompt_service import SubmissionResult
from services.pull_request_service import (
    NothingToCommitError,
    PullRequestError,
    PullRequestResult,
)
from services.session_service import SessionDetails, SessionListSnapshot
from services.session_store import SessionInfo, SessionNotFoundError
from services.settings_service import ChatSettings
from services.status_service import StatusSnapshot
from services.workdir_service import WorkdirService
from tests.api.support import fake_core, make_settings


class _Conversations:
    def __init__(self) -> None:
        self.summaries = [
            ConversationSummary(
                real_id="ses_a",
                title="Alpha",
                created_at=1_700_000_000,
                updated_at=1_700_000_100,
                message_count=1,
                directory="C:/work",
                agent="build",
                is_active=True,
                adopted_name="chat-1",
                name="chat-1",
            )
        ]

    async def list_conversations(self, cid: ConversationKey) -> list[ConversationSummary]:
        return list(self.summaries)

    async def sidebar(self, cid: ConversationKey) -> SidebarSnapshot:
        return SidebarSnapshot(
            sessions=list(self.summaries),
            active_real_id="ses_a",
            workdir="C:/work",
            model="deepseek/deepseek-flash",
            profile_name="Tester",
            state="idle",
            active_name="chat-1",
        )

    async def messages(
        self,
        cid: ConversationKey,
        handle: str,
        limit: int = 50,
        before: int | None = None,
    ) -> list[Message]:
        if handle == "missing":
            raise SessionNotFoundError(handle)
        return [
            Message(
                id="m1",
                role="user",
                text="hola",
                timestamp=1_700_000_000,
                parts=(MessagePart(type="text", text="hola"),),
            )
        ]

    async def workdir_peers(self, cid: ConversationKey, session: str) -> list[str]:
        return ["B"] if session == "A" else []


class _Status:
    async def snapshot(self, cid: ConversationKey) -> StatusSnapshot:
        return StatusSnapshot(
            session_name="chat-1",
            session_real_id="ses_a",
            model="deepseek/deepseek-flash",
            branch="main",
            workdir="C:/work",
            provider="opencode",
            session_count=1,
            created=None,
            last_used=None,
            prompt_count=0,
            uptime_seconds=1,
        )


class _Settings:
    async def get(self, cid: ConversationKey) -> ChatSettings:
        return ChatSettings(
            model="deepseek/deepseek-flash", timeout=60, workdir="C:/work", provider="opencode"
        )

    async def set(self, cid: ConversationKey, key: str, raw: str) -> str | int:
        return raw


class _Catalog:
    async def list(self, cid: ConversationKey) -> ModelCatalogSnapshot:
        option = ModelOption(
            id="deepseek/deepseek-flash", provider="DeepSeek", label="Flash", is_default=True
        )
        return ModelCatalogSnapshot(
            options=(option,),
            groups=(ModelGroup(provider="DeepSeek", label="DeepSeek", options=(option,)),),
            source="http",
            degraded=False,
            fetched_at=datetime(2026, 5, 19, tzinfo=UTC),
        )


class _Workdir:
    def roots(self) -> tuple[Path, ...]:
        return (Path.home(),)

    async def recent(self, cid: ConversationKey) -> tuple[Path, ...]:
        return ()

    async def current(self, cid: ConversationKey) -> Path:
        return Path("C:/work")


class _EffectiveWorkdir:
    async def resolve(self, cid: ConversationKey) -> WorkdirResolution:
        return WorkdirResolution(
            path=Path("C:/work"), source=WorkdirSource.SETTING, mismatch=False
        )


def _info(name: str = "chat-1", real_id: str | None = "ses_a") -> SessionInfo:
    return SessionInfo(
        name=name,
        real_id=real_id,
        title=name,
        created="2026-05-19T00:00:00",
        last_used=None,
        prompt_count=0,
        is_active=True,
    )


class _Sessions:
    async def list_with_discovered(self, cid: ConversationKey) -> SessionListSnapshot:
        return SessionListSnapshot(sessions=(_info(),), unadopted=())

    async def get_info(self, cid: ConversationKey, name: str | None = None) -> SessionDetails:
        target = name or "chat-1"
        if target == "missing":
            raise SessionNotFoundError(target)
        return SessionDetails(
            name=target,
            real_id="ses_a",
            title=target,
            created="2026-05-19T00:00:00",
            last_used=None,
            prompt_count=0,
            enrichment={},
        )

    async def resolve_or_active(self, cid: ConversationKey, requested: str | None) -> SessionInfo:
        return _info()


class _Prompts:
    parallel_enabled = True
    max_concurrent_turns = 3

    def __init__(self, result: SubmissionResult | None = None) -> None:
        self._result = result or SubmissionResult(
            accepted=False, busy=True, reason="session_busy"
        )
        self.calls = 0
        self.views: list[Any] = []

    def active_turns(self, cid: ConversationKey) -> int:
        return 0

    async def submit(
        self,
        cid: ConversationKey,
        session_name: str,
        text: str,
        view: Any,
        *,
        gate: Any = None,
        handler: str = "submit",
        background: bool = False,
        turn_id: str | None = None,
    ) -> SubmissionResult:
        del cid, session_name, text, gate, handler, background, turn_id
        self.calls += 1
        self.views.append(view)
        return self._result

    async def submit_active(
        self,
        cid: ConversationKey,
        text: str,
        view: Any,
        *,
        gate: Any = None,
        handler: str = "submit_active",
        background: bool = False,
        turn_id: str | None = None,
    ) -> SubmissionResult:
        del cid, text, gate, handler, background, turn_id
        self.calls += 1
        self.views.append(view)
        return self._result


def _build(
    tmp_path: Path,
    *,
    prompts: _Prompts | None = None,
    extras: dict[str, Any] | None = None,
    probe: Any = None,
) -> tuple[httpx.AsyncClient, HttpGateway, InProcessGateway]:
    settings = make_settings(tmp_path)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    services: dict[str, Any] = {
        "conversations_service": _Conversations(),
        "status_service": _Status(),
        "settings_service": _Settings(),
        "model_catalog": _Catalog(),
        "workdir_service": _Workdir(),
        "effective_workdir": _EffectiveWorkdir(),
        "session_service": _Sessions(),
        "prompt_service": prompts if prompts is not None else _Prompts(),
        "permission_router": None,
    }
    if extras:
        services.update(extras)
    core = fake_core(**services)
    app = create_app(cast(Any, core), settings, token_store=token_store)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    )
    http_gateway = HttpGateway(
        client, static_token_provider(token), connectivity_probe=probe
    )
    ip_gateway = InProcessGateway(
        cast(Any, core),
        ConversationKey(f"api:{client_id}"),
        connectivity_probe=probe,
    )
    return client, http_gateway, ip_gateway


async def test_sidebar_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    http_dto = await http_gateway.sidebar()
    ip_dto = await ip_gateway.sidebar()
    await client.aclose()
    assert ip_dto.model_dump() == http_dto.model_dump()


async def test_conversations_and_messages_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    assert (await ip_gateway.conversations())[0].model_dump() == (
        await http_gateway.conversations()
    )[0].model_dump()
    assert (await ip_gateway.messages("chat-1"))[0].model_dump() == (
        await http_gateway.messages("chat-1")
    )[0].model_dump()
    await client.aclose()


async def test_workdir_peers_status_settings_models_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    assert (await ip_gateway.workdir_peers("A")).model_dump() == (
        await http_gateway.workdir_peers("A")
    ).model_dump()
    assert (await ip_gateway.status()).model_dump() == (
        await http_gateway.status()
    ).model_dump()
    assert (await ip_gateway.get_settings()).model_dump() == (
        await http_gateway.get_settings()
    ).model_dump()
    assert (await ip_gateway.models()).model_dump() == (
        await http_gateway.models()
    ).model_dump()
    await client.aclose()


async def test_sessions_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    assert (await ip_gateway.list_sessions()).model_dump() == (
        await http_gateway.list_sessions()
    ).model_dump()
    assert (await ip_gateway.session_details("chat-1")).model_dump() == (
        await http_gateway.session_details("chat-1")
    ).model_dump()
    await client.aclose()


async def test_not_found_error_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    with pytest.raises(GatewayNotFoundError) as ip_error:
        await ip_gateway.messages("missing")
    with pytest.raises(GatewayNotFoundError) as http_error:
        await http_gateway.messages("missing")
    await client.aclose()
    assert (ip_error.value.code, ip_error.value.kind) == (
        http_error.value.code,
        http_error.value.kind,
    )


async def test_busy_error_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)
    with pytest.raises(GatewayConflictError) as ip_error:
        await ip_gateway.submit("hola")
    with pytest.raises(GatewayConflictError) as http_error:
        await http_gateway.submit("hola")
    await client.aclose()
    assert ip_error.value.code == http_error.value.code
    assert ip_error.value.reason == http_error.value.reason == "session_busy"


# -- W2: accepted submit success parity (same turn_id semantics) ----------


async def test_accepted_submit_turn_id_parity(tmp_path: Path) -> None:
    """Both adapters report the SAME core-produced turn id on acceptance (W2)."""
    turn_id = "turn_0123456789abcdef"
    prompts = _Prompts(
        SubmissionResult(accepted=True, session_id="ses_a", turn_id=turn_id)
    )
    client, http_gateway, ip_gateway = _build(tmp_path, prompts=prompts)

    http_response = await http_gateway.submit("hola")
    ip_response = await ip_gateway.submit("hola")
    await client.aclose()

    assert http_response.turn_id == ip_response.turn_id == turn_id
    assert http_response.status == ip_response.status == "running"
    # One format across transports: ``turn_<16 hex>`` (no ``t-`` prefix).
    assert http_response.turn_id.startswith("turn_")


# -- S5: in-process idempotency mirrors the API's client_msg_id dedupe -----


async def test_in_process_submit_is_idempotent_by_client_msg_id(
    tmp_path: Path,
) -> None:
    turn_id = "turn_abcdef0123456789"
    prompts = _Prompts(
        SubmissionResult(accepted=True, session_id="ses_a", turn_id=turn_id)
    )
    client, _http_gateway, ip_gateway = _build(tmp_path, prompts=prompts)

    first = await ip_gateway.submit("hola", client_msg_id="msg-1")
    second = await ip_gateway.submit("hola", client_msg_id="msg-1")
    await client.aclose()

    assert first.turn_id == second.turn_id == turn_id
    # The retry was served from the bounded map; no second core submit.
    assert prompts.calls == 1


# -- S6: session_details(None) resolves the active session identically -----


async def test_session_details_active_resolution_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)

    http_details = await http_gateway.session_details()
    ip_details = await ip_gateway.session_details()
    await client.aclose()

    assert http_details.model_dump() == ip_details.model_dump()
    assert http_details.name == "chat-1"


# -- Telegram extras parity (DTOs + PR outcomes + unsupported errors) ------


class _Probe:
    async def get_me(self) -> dict[str, Any]:
        return {"username": "bot_tester"}


class _ExtrasStore:
    def __init__(self) -> None:
        self.reset_calls: list[object] = []
        self.active = SimpleNamespace(name="chat-1")

    async def reset_session(self, cid: object) -> None:
        self.reset_calls.append(cid)

    async def get_active_session(self, cid: object) -> Any:
        del cid
        return self.active


class _ExtrasTranscription:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bytes]] = []

    async def transcribe(self, file_path: str, key: Any = None) -> str | None:
        del key
        path = Path(file_path)
        self.calls.append((path.suffix, path.read_bytes()))
        return "hola mundo"


class _ExtrasPullRequests:
    def __init__(self, *, error: Exception | None = None) -> None:
        self.error = error

    def new_branch_name(self, title: str) -> str:
        return f"feature/{title.lower()}-1234"

    async def create(
        self,
        cid: ConversationKey,
        title: str,
        *,
        branch_name: str | None = None,
    ) -> PullRequestResult:
        del cid
        if self.error is not None:
            raise self.error
        return PullRequestResult(
            branch="feature/test-abcd",
            title=title,
            url="https://github.com/acme/repo/pull/1",
            output="created",
        )


class _ExtrasHealth:
    async def snapshot(
        self, cid: object, *, connectivity_probe: Any = None
    ) -> HealthSnapshot:
        del cid
        connected: bool | None = None
        bot_user = "?"
        if connectivity_probe is not None:
            me = await connectivity_probe.get_me()
            connected = True
            bot_user = str(me.get("username", "?"))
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


class _ProjectsSettings:
    def __init__(self, settings: dict[str, Any] | None = None) -> None:
        self.settings = dict(settings or {})

    async def get_chat_setting(
        self, cid: object, key: str, default: Any = None
    ) -> Any:
        del cid
        return self.settings.get(key, default)

    async def set_chat_setting(self, cid: object, key: str, value: Any) -> None:
        del cid
        self.settings[key] = value


def _make_projects(tmp_path: Path) -> Path:
    projects = tmp_path / "projects"
    projects.mkdir()
    for name in ("Alpha", "beta"):
        project = projects / name
        project.mkdir()
        (project / ".git").mkdir()
    return projects


async def test_extras_parity_across_http_and_in_process(tmp_path: Path) -> None:
    projects = _make_projects(tmp_path)
    workdir_service = WorkdirService(
        _ProjectsSettings({"workdir": str(projects / "beta")}), root=projects
    )
    extras = {
        "session_store": _ExtrasStore(),
        "transcription_service": _ExtrasTranscription(),
        "pull_request_service": _ExtrasPullRequests(),
        "health_service": _ExtrasHealth(),
        "workdir_service": workdir_service,
    }
    client, http_gateway, ip_gateway = _build(
        tmp_path, extras=extras, probe=_Probe()
    )

    assert (await http_gateway.health_probe()).model_dump() == (
        await ip_gateway.health_probe()
    ).model_dump()
    assert await http_gateway.new_branch_name("Titulo") == (
        await ip_gateway.new_branch_name("Titulo")
    )
    assert (await http_gateway.create_pull_request("T", "feature/x")).model_dump() == (
        await ip_gateway.create_pull_request("T", "feature/x")
    ).model_dump()
    assert await http_gateway.transcribe(b"audio-bytes", "note.ogg") == (
        await ip_gateway.transcribe(b"audio-bytes", "note.ogg")
    ) == "hola mundo"
    assert await http_gateway.reset_active_session() == (
        await ip_gateway.reset_active_session()
    ) == "chat-1"
    assert (await http_gateway.wdir_list()).model_dump() == (
        await ip_gateway.wdir_list()
    ).model_dump()
    assert (await http_gateway.wdir_switch("alpha")).model_dump() == (
        await ip_gateway.wdir_switch("alpha")
    ).model_dump()
    await client.aclose()


@pytest.mark.parametrize(
    "error",
    [
        NothingToCommitError("working tree clean"),
        PullRequestError("push", "push failed"),
    ],
)
async def test_pull_request_error_outcome_parity(
    tmp_path: Path, error: Exception
) -> None:
    extras = {
        "session_store": _ExtrasStore(),
        "transcription_service": _ExtrasTranscription(),
        "pull_request_service": _ExtrasPullRequests(error=error),
        "health_service": _ExtrasHealth(),
    }
    client, http_gateway, ip_gateway = _build(tmp_path, extras=extras)

    assert (await http_gateway.create_pull_request("T", "feature/x")).model_dump() == (
        await ip_gateway.create_pull_request("T", "feature/x")
    ).model_dump()
    await client.aclose()


async def test_trigger_update_unsupported_error_parity(tmp_path: Path) -> None:
    client, http_gateway, ip_gateway = _build(tmp_path)

    with pytest.raises(GatewayUnsupportedError) as ip_error:
        await ip_gateway.trigger_update()
    with pytest.raises(GatewayUnsupportedError) as http_error:
        await http_gateway.trigger_update()
    await client.aclose()

    assert (ip_error.value.code, ip_error.value.kind) == (
        http_error.value.code,
        http_error.value.kind,
    ) == ("unsupported", "capability")


async def test_submit_additive_copy_parity(tmp_path: Path) -> None:
    turn_id = "turn_0123456789abcdef"
    prompts = _Prompts(
        SubmissionResult(accepted=True, session_id="ses_a", turn_id=turn_id)
    )
    client, http_gateway, ip_gateway = _build(tmp_path, prompts=prompts)
    view = SimpleNamespace(
        source_label="\U0001f4f1 Telegram", strings=TELEGRAM_STRINGS
    )

    http_response = await http_gateway.submit("hola", view=cast(Any, view))
    ip_response = await ip_gateway.submit("mundo", view=cast(Any, view))
    await client.aclose()

    assert http_response.turn_id == ip_response.turn_id == turn_id
    assert prompts.calls == 2
    http_view = prompts.views[0]
    assert getattr(http_view, "source_label", None) == "\U0001f4f1 Telegram"
    assert http_view.strings.completed == TELEGRAM_STRINGS.completed
    assert prompts.views[1] is view

