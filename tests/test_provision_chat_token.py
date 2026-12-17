"""CLI helpers for loopback chat-token provisioning and revocation."""

from __future__ import annotations

import json
from collections.abc import Callable

import httpx
import pytest

from scripts.provision_chat_token import (
    default_base_url,
    issue_chat_token,
    main,
    revoke_chat_token,
)


def _mock_client(
    handler: Callable[[httpx.Request], httpx.Response],
) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_default_base_url_prefers_api_base_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("API_BASE_URL", "http://proxy.local:9000/")
    assert default_base_url() == "http://proxy.local:9000"


def test_default_base_url_builds_from_host_and_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("API_BASE_URL", raising=False)
    monkeypatch.setenv("API_HOST", "127.0.0.1")
    monkeypatch.setenv("API_PORT", "8123")
    assert default_base_url() == "http://127.0.0.1:8123"


def test_issue_chat_token_posts_admin_payload() -> None:
    seen: list[tuple[str, str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(
            (
                request.method,
                request.url.path,
                json.loads(request.content.decode("utf-8")),
            )
        )
        return httpx.Response(
            200,
            json={
                "token": "secret-token",
                "client_id": "abc123",
                "identity": "telegram:12345",
            },
        )

    with _mock_client(handler) as client:
        payload = issue_chat_token("http://api.local/", 12345, client=client)

    assert seen == [
        ("POST", "/v1/admin/chat-tokens", {"chat_id": 12345}),
    ]
    assert payload == {
        "token": "secret-token",
        "client_id": "abc123",
        "identity": "telegram:12345",
    }


def test_revoke_chat_token_sends_delete() -> None:
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        return httpx.Response(200, json={"revoked": True})

    with _mock_client(handler) as client:
        payload = revoke_chat_token("http://api.local/", "abc123", client=client)

    assert seen == [("DELETE", "/v1/admin/chat-tokens/abc123")]
    assert payload == {"revoked": True}


def test_main_issue_prints_secret_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return httpx.Response(
            200,
            json={
                "token": "secret-token",
                "client_id": "abc123",
                "identity": "telegram:12345",
            },
        )

    with _mock_client(handler) as client:
        code = main(
            ["issue", "12345", "--base-url", "http://api.local"], client=client
        )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert captured.out.count("secret-token") == 1
    assert json.loads(captured.out) == {
        "token": "secret-token",
        "client_id": "abc123",
        "identity": "telegram:12345",
    }


def test_main_revoke_prints_payload(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        return httpx.Response(200, json={"revoked": True})

    with _mock_client(handler) as client:
        code = main(
            ["revoke", "abc123", "--base-url", "http://api.local"], client=client
        )

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {"revoked": True}


def test_main_returns_nonzero_on_http_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"error": {"code": "forbidden", "kind": "auth", "detail": "loopback"}},
        )

    with _mock_client(handler) as client:
        code = main(
            ["issue", "12345", "--base-url", "http://api.local"], client=client
        )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "403" in captured.err
