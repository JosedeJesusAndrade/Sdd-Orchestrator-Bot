"""In-process stack of REAL services for integration flows (task 4.1).

Builds the real ``SessionStore``/``SessionService``/``PromptService``/
``SettingsService``/``WorkdirService`` graph on ``tmp_path``, a scripted fake
engine backend, the real FastAPI app, and a real :class:`HttpGateway` talking to
it through an in-process streaming ASGI transport. No socket, no bot, no Flet,
no real engine, no ``.env``.

The transport is a small streaming replacement for ``httpx.ASGITransport``
(which buffers the whole body and cannot serve the never-ending SSE stream) so
``HttpGateway.events()`` can be exercised end to end.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, cast

import httpx
import pytest

from api.app import create_app
from api.config import ApiSettings
from api.keys import mint_conversation_key
from api.tokens import TokenStore
from gateway.auth import static_token_provider
from gateway.http import HttpGateway
from services.agent_sessions import ConversationSummary
from services.ai_backend import AIBackendResult
from services.conversation import ConversationKey
from services.effective_workdir import EffectiveWorkdir
from services.prompt_service import PromptService
from services.session_service import SessionService
from services.session_store import SessionStore
from services.settings_service import SettingsService
from services.workdir_service import WorkdirService
from tests.api.support import fake_core, make_settings


class _ASGIResponseStream(httpx.AsyncByteStream):
    """Streaming response body backed by the ASGI app's ``send`` channel."""

    def __init__(
        self,
        queue: asyncio.Queue[bytes | BaseException | None],
        app_task: asyncio.Task[None],
        disconnect: asyncio.Event,
    ) -> None:
        self._queue = queue
        self._app_task = app_task
        self._disconnect = disconnect

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while True:
            item = await self._queue.get()
            if item is None:
                return
            if isinstance(item, BaseException):
                raise item
            yield item

    async def aclose(self) -> None:
        self._disconnect.set()
        if self._app_task.done():
            return
        try:
            await asyncio.wait_for(asyncio.shield(self._app_task), timeout=2.0)
        except TimeoutError:
            self._app_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._app_task
        except Exception:
            return


class _StreamingASGITransport(httpx.AsyncBaseTransport):
    """In-process ASGI transport with true streaming and client disconnect."""

    def __init__(self, app: Any) -> None:
        self._app = app

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        body = await request.aread()
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": request.method,
            "headers": [(key.lower(), value) for key, value in request.headers.raw],
            "scheme": request.url.scheme,
            "path": request.url.path,
            "raw_path": request.url.raw_path.split(b"?", 1)[0],
            "query_string": request.url.query,
            "server": (request.url.host, request.url.port),
            "client": ("127.0.0.1", 123),
            "root_path": "",
        }
        queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue()
        started = asyncio.Event()
        disconnect = asyncio.Event()
        meta: dict[str, Any] = {}
        request_sent = False

        async def receive() -> dict[str, Any]:
            nonlocal request_sent
            if not request_sent:
                request_sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            await disconnect.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict[str, Any]) -> None:
            kind = message["type"]
            if kind == "http.response.start":
                meta["status"] = int(message["status"])
                meta["headers"] = list(message.get("headers", []))
                started.set()
            elif kind == "http.response.body":
                chunk = message.get("body", b"")
                if chunk:
                    await queue.put(bytes(chunk))
                if not message.get("more_body", False):
                    await queue.put(None)

        async def run_app() -> None:
            try:
                await self._app(scope, receive, send)
            except BaseException as exc:
                if not started.is_set():
                    meta["error"] = exc
                    started.set()
                else:
                    await queue.put(exc)
                raise

        app_task = asyncio.create_task(run_app())
        started_wait = asyncio.create_task(started.wait())
        try:
            await asyncio.wait(
                {app_task, started_wait}, return_when=asyncio.FIRST_COMPLETED
            )
        except asyncio.CancelledError:
            started_wait.cancel()
            app_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await app_task
            raise
        finally:
            if not started_wait.done():
                started_wait.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await started_wait

        if "status" not in meta:
            if not app_task.done():
                app_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await app_task
            else:
                with contextlib.suppress(Exception):
                    app_task.exception()
            error = meta.get("error")
            if isinstance(error, BaseException):
                raise error
            raise RuntimeError("ASGI app did not start a response")

        return httpx.Response(
            int(meta["status"]),
            headers=list(meta.get("headers", [])),
            stream=_ASGIResponseStream(queue, app_task, disconnect),
        )


class _StubCatalog:
    """SessionCatalog stub: no agent history database or CLI is touched."""

    async def get_session(self, real_id: str) -> ConversationSummary | None:
        return None


async def _no_sessions() -> list[dict[str, Any]]:
    return []


async def _no_stats(real_id: str) -> dict[str, Any]:
    return {}


def _no_invalidate() -> None:
    return None


class _ScriptedBackend:
    """Deterministic fake ``AIBackend`` (no engine, no subprocess)."""

    supports_live_progress = True

    def __init__(
        self,
        *,
        stdout: str = "scripted reply",
        session_id: str = "ses_scripted1",
        progress: tuple[str, ...] = ("working",),
    ) -> None:
        self.stdout = stdout
        self.session_id = session_id
        self.progress = progress
        self.calls: list[dict[str, object]] = []
        self.cancelled = False

    async def execute(
        self,
        prompt: str,
        model: str,
        session_id: str | None,
        agent: str | None = None,
        workdir: str | None = None,
        source_label: str = "",
        timeout: float | None = None,
        on_progress: Callable[[str], Awaitable[None]] | None = None,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> AIBackendResult:
        self.calls.append(
            {
                "prompt": prompt,
                "model": model,
                "session_id": session_id,
                "agent": agent,
                "workdir": workdir,
                "source_label": source_label,
                "timeout": timeout,
            }
        )
        if on_progress is not None:
            for chunk in self.progress:
                await on_progress(chunk)
        return AIBackendResult(stdout=self.stdout, session_id=self.session_id)

    def cancel(self) -> None:
        self.cancelled = True


class _ScriptedProviderFactory:
    def __init__(self, backend: _ScriptedBackend) -> None:
        self.backend = backend
        self.providers: list[str] = []

    def create(self, provider: str | None = None, **kwargs: Any) -> _ScriptedBackend:
        del kwargs
        self.providers.append(provider or "opencode")
        return self.backend


@dataclass
class RealServiceStack:
    """Real services + fake engine backend + ASGI app + authenticated gateway."""

    store: SessionStore
    session_service: SessionService
    prompt_service: PromptService
    settings_service: SettingsService
    workdir_service: WorkdirService
    settings: ApiSettings
    token_store: TokenStore
    token: str
    client_id: str
    cid: ConversationKey
    app: Any
    http: httpx.AsyncClient
    gateway: HttpGateway
    backend: _ScriptedBackend
    session_path: Path
    work_root: Path
    initial_workdir: Path
    target_workdir: Path


@pytest.fixture
async def real_service_stack(tmp_path: Path) -> AsyncIterator[RealServiceStack]:
    session_path = tmp_path / "sessions.json"
    store = SessionStore(session_path)
    work_root = tmp_path / "work"
    initial_workdir = work_root / "project-a"
    target_workdir = work_root / "project-b"
    initial_workdir.mkdir(parents=True)
    target_workdir.mkdir(parents=True)

    settings = replace(make_settings(tmp_path), sse_heartbeat=0.01)
    token_store = TokenStore(settings.tokens_path)
    token, client_id = token_store.issue()
    cid = mint_conversation_key(client_id)
    await store.set_chat_setting(cid, "workdir", str(initial_workdir))

    catalog = _StubCatalog()
    effective_workdir = EffectiveWorkdir(store, catalog, initial_workdir)
    workdir_service = WorkdirService(store, root=work_root, home=tmp_path)
    session_service = SessionService(
        store,
        catalog=catalog,
        effective_workdir=effective_workdir,
        fetch_sessions=_no_sessions,
        session_stats=_no_stats,
        invalidate_sessions_cache=_no_invalidate,
    )
    backend = _ScriptedBackend()
    factory = _ScriptedProviderFactory(backend)
    prompt_service = PromptService(
        store,
        factory,
        effective_workdir=effective_workdir,
        session_service=session_service,
    )
    settings_service = SettingsService(store, workdir_service=workdir_service)
    core = fake_core(
        session_store=store,
        session_service=session_service,
        prompt_service=prompt_service,
        settings_service=settings_service,
        workdir_service=workdir_service,
        effective_workdir=effective_workdir,
    )
    app = create_app(cast(Any, core), settings, token_store=token_store)
    http = httpx.AsyncClient(
        transport=_StreamingASGITransport(app), base_url="http://test"
    )
    gateway = HttpGateway(http, static_token_provider(token))
    stack = RealServiceStack(
        store=store,
        session_service=session_service,
        prompt_service=prompt_service,
        settings_service=settings_service,
        workdir_service=workdir_service,
        settings=settings,
        token_store=token_store,
        token=token,
        client_id=client_id,
        cid=cid,
        app=app,
        http=http,
        gateway=gateway,
        backend=backend,
        session_path=session_path,
        work_root=work_root,
        initial_workdir=initial_workdir,
        target_workdir=target_workdir,
    )
    try:
        yield stack
    finally:
        await http.aclose()
