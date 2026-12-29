"""CLI helpers for loopback chat-token provisioning and revocation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest

from frontends.telegram.token_store import ChatTokenCredentials, ChatTokenStore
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


def _issue_response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "token": "secret-token",
            "client_id": "abc123",
            "identity": "telegram:12345",
        },
    )


def test_main_issue_prints_secret_once_and_persists_to_store(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "nested" / "data" / "telegram_tokens.json"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        return _issue_response()

    with _mock_client(handler) as client:
        code = main(
            [
                "issue",
                "12345",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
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

    store = ChatTokenStore(tokens_path)
    assert store.get(12345) == ChatTokenCredentials(
        token="secret-token",
        client_id="abc123",
        identity="telegram:12345",
    )
    raw = tokens_path.read_bytes()
    assert not raw.startswith(b"\xef\xbb\xbf")
    assert json.loads(raw.decode("utf-8")) == {
        "12345": {
            "token": "secret-token",
            "client_id": "abc123",
            "identity": "telegram:12345",
        }
    }
    assert not tokens_path.with_name(f"{tokens_path.name}.tmp").exists()


def test_main_issue_preserves_other_chats_in_store(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "telegram_tokens.json"
    other = ChatTokenCredentials(
        token="other-token",
        client_id="other-client",
        identity="telegram:111",
    )
    ChatTokenStore(tokens_path).save({111: other})

    with _mock_client(lambda request: _issue_response()) as client:
        code = main(
            [
                "issue",
                "12345",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    capsys.readouterr()
    assert code == 0
    loaded = ChatTokenStore(tokens_path).load()
    assert loaded[111] == other
    assert loaded[12345].token == "secret-token"


@pytest.mark.parametrize("flag", ["--no-persist", "--print-only"])
def test_main_issue_no_persist_skips_store_and_keeps_json_output(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    flag: str,
) -> None:
    tokens_path = tmp_path / "nested" / "telegram_tokens.json"

    with _mock_client(lambda request: _issue_response()) as client:
        code = main(
            [
                "issue",
                "12345",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
                flag,
            ],
            client=client,
        )

    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    assert json.loads(captured.out) == {
        "token": "secret-token",
        "client_id": "abc123",
        "identity": "telegram:12345",
    }
    assert not tokens_path.exists()


def test_main_issue_invalid_payload_fails_without_writing_or_leaking_token(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "telegram_tokens.json"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"token": "secret-token"})

    with _mock_client(handler) as client:
        code = main(
            [
                "issue",
                "12345",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "secret-token" not in captured.err
    assert "client_id" in captured.err
    assert not tokens_path.exists()


def test_main_revoke_prints_payload_without_creating_missing_store(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "nested" / "telegram_tokens.json"

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        return httpx.Response(200, json={"revoked": True})

    with _mock_client(handler) as client:
        code = main(
            [
                "revoke",
                "abc123",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {"revoked": True}
    assert not tokens_path.exists()


def test_main_revoke_removes_matching_local_entry_and_preserves_others(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(tokens_path)
    store.save(
        {
            111: ChatTokenCredentials("token-111", "client-111", "telegram:111"),
            222: ChatTokenCredentials("token-222", "client-222", "telegram:222"),
        }
    )

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        assert request.url.path == "/v1/admin/chat-tokens/client-111"
        return httpx.Response(200, json={"revoked": True})

    with _mock_client(handler) as client:
        code = main(
            [
                "revoke",
                "client-111",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {"revoked": True}
    loaded = store.load()
    assert set(loaded) == {222}
    assert loaded[222].token == "token-222"


def test_main_revoke_last_local_entry_clears_store_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(tokens_path)
    store.save({111: ChatTokenCredentials("token-111", "client-111", "telegram:111")})

    with _mock_client(lambda request: httpx.Response(200, json={"revoked": True})) as client:
        code = main(
            [
                "revoke",
                "client-111",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    capsys.readouterr()
    assert code == 0
    assert store.load() == {}
    assert not tokens_path.exists()


def test_main_revoke_keeps_local_entry_when_api_reports_not_revoked(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    tokens_path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(tokens_path)
    store.save({111: ChatTokenCredentials("token-111", "client-111", "telegram:111")})

    with _mock_client(lambda request: httpx.Response(200, json={"revoked": False})) as client:
        code = main(
            [
                "revoke",
                "client-111",
                "--base-url",
                "http://api.local",
                "--tokens-path",
                str(tokens_path),
            ],
            client=client,
        )

    captured = capsys.readouterr()
    assert code == 0
    assert json.loads(captured.out) == {"revoked": False}
    assert store.get(111) is not None


@pytest.mark.parametrize("cwd_kind", ["repo_root", "other_cwd"])
def test_direct_script_execution_help_imports_repo_modules(
    cwd_kind: str,
    tmp_path: Path,
) -> None:
    repo_root = Path(__file__).resolve().parent.parent
    cwd = repo_root if cwd_kind == "repo_root" else tmp_path
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    result = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "provision_chat_token.py"), "--help"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert "ModuleNotFoundError" not in result.stderr
    assert "issue" in result.stdout
    assert "revoke" in result.stdout


def test_main_returns_nonzero_on_http_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            json={"error": {"code": "forbidden", "kind": "auth", "detail": "loopback"}},
        )

    with _mock_client(handler) as client:
        code = main(["issue", "12345", "--base-url", "http://api.local"], client=client)

    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert "403" in captured.err
