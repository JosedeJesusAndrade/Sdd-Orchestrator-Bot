"""ChatTokenStore: per-chat JSON persistence, atomic writes, providers."""

from __future__ import annotations

import json
import logging
import os
import sys
from pathlib import Path

import pytest

from frontends.telegram.token_store import (
    DEFAULT_CHAT_TOKENS_PATH,
    DEFAULT_TOKENS_PATH,
    ChatTokenCredentials,
    ChatTokenStore,
)
from gateway.errors import GatewayAuthError


def _creds(chat_id: int, token: str | None = None) -> ChatTokenCredentials:
    return ChatTokenCredentials(
        token=token or f"token-{chat_id}",
        client_id=f"client-{chat_id}",
        identity=f"telegram:{chat_id}",
    )


def test_default_path_is_data_telegram_tokens_json() -> None:
    assert Path("data") / "telegram_tokens.json" == DEFAULT_TOKENS_PATH
    assert DEFAULT_CHAT_TOKENS_PATH == DEFAULT_TOKENS_PATH
    assert ChatTokenStore().path == DEFAULT_TOKENS_PATH


def test_round_trip_save_and_load(tmp_path: Path) -> None:
    store = ChatTokenStore(tmp_path / "telegram_tokens.json")
    tokens = {12345: _creds(12345), -100123: _creds(-100123)}
    store.save(tokens)

    loaded = store.load()
    assert loaded == tokens
    assert store.get(12345) == tokens[12345]


def test_load_missing_file_returns_empty(tmp_path: Path) -> None:
    store = ChatTokenStore(tmp_path / "missing.json")
    assert store.load() == {}
    store.clear()


def test_load_corrupted_json_returns_empty(tmp_path: Path) -> None:
    path = tmp_path / "telegram_tokens.json"
    path.write_text("{not-json", encoding="utf-8")
    store = ChatTokenStore(path)
    assert store.load() == {}


def test_load_skips_invalid_entries(tmp_path: Path) -> None:
    path = tmp_path / "telegram_tokens.json"
    path.write_text(
        json.dumps(
            {
                "123": {"token": "tok", "client_id": "cid", "identity": "telegram:123"},
                "bad": {"token": "x", "client_id": "y"},
                "456": {"token": "", "client_id": "cid"},
                "789": {"token": "tok2", "client_id": "cid2"},
            }
        ),
        encoding="utf-8",
    )
    loaded = ChatTokenStore(path).load()
    assert set(loaded) == {123, 789}
    assert loaded[123].identity == "telegram:123"
    assert loaded[789].identity == "telegram:789"


def test_save_replaces_atomically_without_leftover_tmp(tmp_path: Path) -> None:
    path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(path)
    store.save({123: _creds(123, token="first")})
    store.save({123: _creds(123, token="second"), 456: _creds(456)})

    loaded = store.load()
    assert loaded[123].token == "second"
    assert loaded[456].token == "token-456"
    assert not path.with_name(f"{path.name}.tmp").exists()


def test_clear_removes_file(tmp_path: Path) -> None:
    path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(path)
    store.save({123: _creds(123)})
    assert path.exists()
    store.clear()
    assert not path.exists()
    store.clear()


def test_token_provider_returns_chat_token(tmp_path: Path) -> None:
    store = ChatTokenStore(tmp_path / "telegram_tokens.json")
    store.save({123: _creds(123, token="secret-token")})
    provider = store.token_provider(123)
    assert provider() == "secret-token"


def test_token_provider_missing_chat_raises_auth_error(tmp_path: Path) -> None:
    store = ChatTokenStore(tmp_path / "telegram_tokens.json")
    provider = store.token_provider(999)
    with pytest.raises(GatewayAuthError) as excinfo:
        provider()
    assert excinfo.value.code == "unauthorized"
    assert excinfo.value.kind == "auth"


def test_store_does_not_log_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(path)
    with caplog.at_level(logging.DEBUG, logger="opencode_bot"):
        store.save({123: _creds(123, token="very-secret")})
        assert store.token_provider(123)() == "very-secret"
        store.clear()
    assert "very-secret" not in caplog.text


def test_saved_file_hardening_matches_platform_contract(tmp_path: Path) -> None:
    path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(path)
    tokens = {123: _creds(123)}
    store.save(tokens)

    if sys.platform == "win32":
        # Windows ``chmod`` does not program ACLs (only the read-only flag);
        # hardening is best-effort and must not raise, and the owner can read it.
        assert path.is_file()
        assert os.access(path, os.R_OK)
        assert store.load() == tokens
    else:
        assert os.stat(path).st_mode & 0o777 == 0o600
        assert store.load() == tokens


def test_harden_tolerates_chmod_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_chmod(self: Path, mode: int, *args: object, **kwargs: object) -> None:
        raise PermissionError(f"chmod denied: {mode}")

    monkeypatch.setattr(Path, "chmod", failing_chmod)
    path = tmp_path / "telegram_tokens.json"
    store = ChatTokenStore(path)
    tokens = {123: _creds(123)}
    store.save(tokens)

    assert store.load() == tokens
    assert not path.with_name(f"{path.name}.tmp").exists()
