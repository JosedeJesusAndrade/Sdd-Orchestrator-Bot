"""Flet API-client bootstrap: pair once, persist, migrate, reuse (R-FLET-09/R-ID-02).

``prepare_client`` is the startup seam extracted from ``main``. It is driven here
with an ``httpx.MockTransport`` so the whole pairing → token persistence →
identity-migration flow is exercised without a live server or Flet session.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from flet_app.main import ClientSession, client_msg_id_for_send, prepare_client
from flet_app.runtime import FletAppRuntime
from gateway.auth import LocalClientStateStore, LocalTokenStore
from gateway.errors import GatewayTransportError


def _transport(seen: list[tuple[str, str]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/pairing/code":
            return httpx.Response(200, json={"code": "abc123", "expires_in": 300})
        if request.url.path == "/v1/pairing/exchange":
            return httpx.Response(200, json={"token": "tok-1", "client_id": "client-1"})
        if request.url.path == "/v1/identity/migrate":
            return httpx.Response(
                200,
                json={"migrated": False, "outcome": "noop_no_source", "sessions": 0},
            )
        raise AssertionError(f"unexpected path {request.url.path}")

    return httpx.MockTransport(handler)


async def _prepare(
    tmp_path: Path,
    seen: list[tuple[str, str]],
) -> tuple[ClientSession, LocalTokenStore]:
    store = LocalTokenStore(tmp_path / "data" / "flet_client.json")
    http = httpx.AsyncClient(transport=_transport(seen), base_url="http://test")
    session = await prepare_client(
        base_url="http://test",
        store=store,
        http=http,
        runtime=FletAppRuntime.WORKSHOP,
    )
    return session, store


async def test_first_run_pairs_persists_and_migrates(tmp_path: Path) -> None:
    seen: list[tuple[str, str]] = []

    session, store = await _prepare(tmp_path, seen)

    assert session.credentials.token == "tok-1"
    assert session.credentials.client_id == "client-1"
    # Persisted for the next launch.
    persisted = store.load()
    assert persisted is not None
    assert persisted.token == "tok-1"
    # Pairing happened before the identity migration.
    assert seen == [
        ("POST", "/v1/pairing/code"),
        ("POST", "/v1/pairing/exchange"),
        ("POST", "/v1/identity/migrate"),
    ]
    await session.http.aclose()


async def test_second_launch_reuses_the_token(tmp_path: Path) -> None:
    seen: list[tuple[str, str]] = []
    session, store = await _prepare(tmp_path, seen)
    await session.http.aclose()

    second_seen: list[tuple[str, str]] = []
    http = httpx.AsyncClient(transport=_transport(second_seen), base_url="http://test")
    second = await prepare_client(
        base_url="http://test",
        store=store,
        http=http,
        runtime=FletAppRuntime.WORKSHOP,
    )

    assert second.credentials.token == "tok-1"
    # No re-pairing: only the (idempotent) migration runs on the next launch.
    assert second_seen == [("POST", "/v1/identity/migrate")]
    await second.http.aclose()


async def test_unreachable_api_raises_a_transport_error(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no api", request=request)

    store = LocalTokenStore(tmp_path / "flet_client.json")
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url="http://test")

    with pytest.raises(GatewayTransportError):
        await prepare_client(
            base_url="http://test",
            store=store,
            http=http,
            runtime=FletAppRuntime.WORKSHOP,
        )
    await http.aclose()


def test_retry_after_transport_failure_reuses_the_same_client_msg_id(
    tmp_path: Path,
) -> None:
    store = LocalClientStateStore(tmp_path / "flet_client_state.json")

    first = client_msg_id_for_send(store, text="hola", session="chat-1")
    retried = client_msg_id_for_send(store, text="hola", session="chat-1")
    assert retried == first

    store.clear_pending_send()
    next_send = client_msg_id_for_send(store, text="hola", session="chat-1")
    assert next_send != first
