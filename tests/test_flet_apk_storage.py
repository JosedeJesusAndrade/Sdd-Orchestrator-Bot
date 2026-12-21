"""APK storage parity: writable token/state paths, preseeded pairing, retry ids.

Covers R-APK-03 (``FLET_APP_STORAGE_DATA`` vs dev fallback, never the read-only
bundle) and the shared Flet/APK retry-key helper used by ``on_send``.
Hermetic: every path lives under ``tmp_path``.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from flet_app.data.event_pump import CursorWriteCoalescer
from flet_app.main import client_msg_id_for_send, prepare_client
from flet_app.runtime import FletAppRuntime
from gateway.auth import (
    DEFAULT_CLIENT_STATE_PATH,
    DEFAULT_TOKEN_PATH,
    ClientState,
    LocalClientStateStore,
    LocalTokenStore,
    resolve_client_state_path,
    resolve_token_path,
)
from gateway.errors import GatewayTransportError


def _transport(
    seen: list[tuple[str, str]],
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/pairing/code":
            return httpx.Response(200, json={"code": "abc123", "expires_in": 300})
        if request.url.path == "/v1/pairing/exchange":
            return httpx.Response(200, json={"token": "tok-apk", "client_id": "apk-1"})
        if request.url.path == "/v1/identity/migrate":
            return httpx.Response(
                200,
                json={"migrated": False, "outcome": "noop_no_source", "sessions": 0},
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return httpx.MockTransport(handler)


def test_resolve_token_path_prefers_writable_app_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))

    assert resolve_token_path() == tmp_path / "flet_client.json"
    assert resolve_client_state_path() == tmp_path / "flet_client_state.json"


@pytest.mark.parametrize("value", [None, "", "   "])
def test_resolve_token_path_dev_fallback_without_env(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("FLET_APP_STORAGE_DATA", raising=False)
    else:
        monkeypatch.setenv("FLET_APP_STORAGE_DATA", value)

    assert resolve_token_path() == DEFAULT_TOKEN_PATH == Path("data") / "flet_client.json"
    assert (
        resolve_client_state_path()
        == DEFAULT_CLIENT_STATE_PATH
        == Path("data") / "flet_client_state.json"
    )


def test_local_token_store_save_creates_writable_parent(tmp_path: Path) -> None:
    from gateway.auth import ClientCredentials

    path = tmp_path / "storage" / "data" / "flet_client.json"
    store = LocalTokenStore(path)
    store.save(ClientCredentials(token="t-1", client_id="c-1"))

    assert path.is_file()
    persisted = store.load()
    assert persisted is not None
    assert persisted.token == "t-1"


async def test_prepare_client_apk_exchanges_code_only_and_persists_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    seen: list[tuple[str, str]] = []
    http = httpx.AsyncClient(transport=_transport(seen), base_url="https://api.example.com")

    session = await prepare_client(
        base_url="https://api.example.com",
        pairing_code="abc123",
        http=http,
    )
    await session.http.aclose()

    token_file = tmp_path / "flet_client.json"
    assert token_file.is_file()
    assert json.loads(token_file.read_text(encoding="utf-8"))["token"] == "tok-apk"
    config_file = tmp_path / "flet_client_config.json"
    assert config_file.is_file()
    assert (
        json.loads(config_file.read_text(encoding="utf-8"))["api_base_url"]
        == "https://api.example.com"
    )
    # APK is exchange-only: NEVER requests /v1/pairing/code.
    assert seen == [
        ("POST", "/v1/pairing/exchange"),
        ("POST", "/v1/identity/migrate"),
    ]


async def test_prepare_client_workshop_keeps_loopback_pairing_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("FLET_APP_STORAGE_DATA", raising=False)
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    seen: list[tuple[str, str]] = []
    store = LocalTokenStore(tmp_path / "flet_client.json")
    http = httpx.AsyncClient(transport=_transport(seen), base_url="http://test")

    session = await prepare_client(
        base_url="http://test",
        store=store,
        http=http,
        runtime=FletAppRuntime.WORKSHOP,
    )
    await session.http.aclose()

    assert session.credentials.token == "tok-apk"
    assert seen == [
        ("POST", "/v1/pairing/code"),
        ("POST", "/v1/pairing/exchange"),
        ("POST", "/v1/identity/migrate"),
    ]


async def test_prepare_client_reuses_preseeded_apk_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))
    monkeypatch.delenv("FLET_APP_RUNTIME", raising=False)
    from gateway.auth import ClientCredentials

    store = LocalTokenStore(resolve_token_path())
    store.save(ClientCredentials(token="pre-tok", client_id="pre-client"))
    seen: list[tuple[str, str]] = []
    http = httpx.AsyncClient(transport=_transport(seen), base_url="https://api.example.com")

    session = await prepare_client(base_url="https://api.example.com", http=http)
    await session.http.aclose()

    assert session.credentials.token == "pre-tok"
    # A preseeded token skips pairing (both code and exchange) entirely.
    assert seen == [("POST", "/v1/identity/migrate")]


def test_client_state_store_roundtrip_and_tolerant_load(tmp_path: Path) -> None:
    path = tmp_path / "state" / "flet_client_state.json"
    store = LocalClientStateStore(path)

    assert store.load() == ClientState()
    store.set_last_event_id(42)
    store.save_pending_send("cid-1", "hola", "chat-1")
    loaded = store.load()
    assert loaded.last_event_id == 42
    assert loaded.pending_client_msg_id == "cid-1"
    assert loaded.pending_text == "hola"
    assert loaded.pending_session == "chat-1"

    store.clear_pending_send()
    cleared = store.load()
    assert cleared.last_event_id == 42
    assert cleared.pending_client_msg_id is None

    path.write_text("{not-json", encoding="utf-8")
    assert LocalClientStateStore(path).load() == ClientState()


def test_client_state_store_caches_state_in_memory(tmp_path: Path) -> None:
    path = tmp_path / "flet_client_state.json"
    store = LocalClientStateStore(path)

    store.set_last_event_id(7)
    # Mutations reuse the in-memory cache (no reload of the file per flush).
    assert store.load().last_event_id == 7
    store.save_pending_send("cid-1", "hola", "chat-1")
    assert store.load().pending_client_msg_id == "cid-1"
    store.clear_pending_send()

    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert persisted["last_event_id"] == 7
    assert "pending_client_msg_id" not in persisted
    # A fresh store reads the same durable state back from disk.
    assert LocalClientStateStore(path).load() == store.load()


def test_client_state_store_clear_last_event_id_updates_cache_and_disk(
    tmp_path: Path,
) -> None:
    path = tmp_path / "flet_client_state.json"
    store = LocalClientStateStore(path)

    store.set_last_event_id(66)
    store.save_pending_send("cid-1", "hola", "chat-1")
    store.clear_last_event_id()

    assert store.load().last_event_id is None
    assert store.load().pending_client_msg_id == "cid-1"
    persisted = json.loads(path.read_text(encoding="utf-8"))
    assert "last_event_id" not in persisted
    assert persisted["pending_client_msg_id"] == "cid-1"
    fresh = LocalClientStateStore(path).load()
    assert fresh.last_event_id is None
    assert fresh.pending_client_msg_id == "cid-1"

    # Idempotent/no-op when there is no cursor, and tolerant of missing/corrupt.
    store.clear_last_event_id()
    missing = LocalClientStateStore(tmp_path / "missing.json")
    missing.clear_last_event_id()
    assert missing.load() == ClientState()

    corrupt_path = tmp_path / "corrupt.json"
    corrupt_path.write_text("{not-json", encoding="utf-8")
    corrupt = LocalClientStateStore(corrupt_path)
    corrupt.clear_last_event_id()
    assert corrupt.load() == ClientState()


def test_client_msg_id_is_stable_for_retry_and_new_after_edit(tmp_path: Path) -> None:
    store = LocalClientStateStore(tmp_path / "flet_client_state.json")

    first = client_msg_id_for_send(store, text="hola", session="chat-1")
    retry = client_msg_id_for_send(store, text="hola", session="chat-1")
    assert retry == first

    edited = client_msg_id_for_send(store, text="hola otra vez", session="chat-1")
    assert edited != first

    store.clear_pending_send()
    fresh = client_msg_id_for_send(store, text="hola otra vez", session="chat-1")
    assert fresh != edited


async def test_prepare_client_still_raises_transport_error_with_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FLET_APP_STORAGE_DATA", str(tmp_path))

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no api", request=request)

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="https://api.example.com"
    )
    with pytest.raises(GatewayTransportError):
        await prepare_client(
            base_url="https://api.example.com",
            pairing_code="abc123",
            http=http,
        )
    await http.aclose()


class _FakeTimer:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class _FakeScheduler:
    def __init__(self) -> None:
        self._jobs: list[tuple[Callable[[], None], _FakeTimer]] = []

    def __call__(self, delay: float, callback: Callable[[], None]) -> _FakeTimer:
        timer = _FakeTimer()
        self._jobs.append((callback, timer))
        return timer

    def fire(self) -> None:
        jobs = self._jobs
        self._jobs = []
        for callback, timer in jobs:
            if not timer.cancelled:
                callback()


def test_cursor_coalescer_persists_durable_burst_once_to_apk_storage(
    tmp_path: Path,
) -> None:
    store = LocalClientStateStore(tmp_path / "flet_client_state.json")
    scheduler = _FakeScheduler()
    coalescer = CursorWriteCoalescer(
        store.set_last_event_id,
        window=0.5,
        schedule=scheduler,
        cancel=lambda timer: timer.cancel(),
    )

    coalescer.record(10)
    coalescer.record(11)
    coalescer.record(12)
    assert store.load().last_event_id is None

    scheduler.fire()
    assert store.load().last_event_id == 12
    assert coalescer.pending is None

    coalescer.record(13)
    coalescer.flush()
    assert store.load().last_event_id == 13
    scheduler.fire()
    assert store.load().last_event_id == 13
