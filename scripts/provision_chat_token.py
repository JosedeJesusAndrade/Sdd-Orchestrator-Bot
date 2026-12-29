#!/usr/bin/env python3
"""Provision or revoke Telegram chat tokens through the loopback admin API.

``issue`` persists the issued credentials into the bot's
``ChatTokenStore`` file (``data/telegram_tokens.json`` by default) so the bot
can use them after a restart; the one-time JSON payload is still printed to
stdout. Use ``--no-persist`` (alias ``--print-only``) to skip the local write or
``--tokens-path`` to target another file. ``revoke`` removes any local entry
matching the revoked ``client_id`` so a revoked token is not kept on disk.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import cast
from urllib.parse import quote

import httpx
from dotenv import load_dotenv

# Make the repository importable when this file is executed directly
# (``python scripts/provision_chat_token.py``): sys.path[0] would otherwise be
# ``scripts/`` and ``import frontends`` would fail.
_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from frontends.telegram.token_store import (  # noqa: E402
    DEFAULT_TOKENS_PATH,
    ChatTokenCredentials,
    ChatTokenStore,
)

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000
_DEFAULT_TIMEOUT = 30.0

# Load the same repo-root .env the bot/API read; existing process env wins.
_ENV_PATH = Path(__file__).resolve().parent.parent / ".env"
load_dotenv(_ENV_PATH)


def default_base_url() -> str:
    """Resolve the API base URL from env, defaulting to loopback."""
    raw = os.getenv("API_BASE_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    host = os.getenv("API_HOST", _DEFAULT_HOST).strip() or _DEFAULT_HOST
    port = os.getenv("API_PORT", str(_DEFAULT_PORT)).strip() or str(_DEFAULT_PORT)
    return f"http://{host}:{port}"


def _required_field(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"admin API response missing {key}")
    return value


def persist_chat_token(
    chat_id: int,
    payload: Mapping[str, object],
    *,
    tokens_path: str | Path = DEFAULT_TOKENS_PATH,
) -> ChatTokenCredentials:
    """Persist issued credentials atomically via ``ChatTokenStore``.

    Existing chats in ``tokens_path`` are preserved. Invalid payloads fail
    before any write and never include secret material in the error.
    """
    token = _required_field(payload, "token")
    client_id = _required_field(payload, "client_id")
    raw_identity = payload.get("identity")
    identity = (
        raw_identity if isinstance(raw_identity, str) and raw_identity else f"telegram:{chat_id}"
    )
    credentials = ChatTokenCredentials(
        token=token,
        client_id=client_id,
        identity=identity,
    )
    store = ChatTokenStore(tokens_path)
    tokens = store.load()
    tokens[chat_id] = credentials
    store.save(tokens)
    return credentials


def remove_local_chat_token(
    client_id: str,
    *,
    tokens_path: str | Path = DEFAULT_TOKENS_PATH,
) -> bool:
    """Remove local entries matching ``client_id``; no write when absent."""
    store = ChatTokenStore(tokens_path)
    tokens = store.load()
    remaining = {
        chat_id: credentials
        for chat_id, credentials in tokens.items()
        if credentials.client_id != client_id
    }
    if len(remaining) == len(tokens):
        return False
    if remaining:
        store.save(remaining)
    else:
        store.clear()
    return True


def _response_json(response: httpx.Response) -> dict[str, object]:
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("unexpected response body from admin API")
    return cast(dict[str, object], payload)


def issue_chat_token(
    base_url: str,
    chat_id: int,
    *,
    client: httpx.Client | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, object]:
    """POST ``/v1/admin/chat-tokens`` and return the one-time credentials payload."""
    own = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        response = http.post(
            f"{base_url.rstrip('/')}/v1/admin/chat-tokens",
            json={"chat_id": chat_id},
        )
        response.raise_for_status()
        return _response_json(response)
    finally:
        if own:
            http.close()


def revoke_chat_token(
    base_url: str,
    client_id: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = _DEFAULT_TIMEOUT,
) -> dict[str, object]:
    """DELETE ``/v1/admin/chat-tokens/{client_id}`` and return the revoke payload."""
    own = client is None
    http = client if client is not None else httpx.Client(timeout=timeout)
    try:
        response = http.delete(
            f"{base_url.rstrip('/')}/v1/admin/chat-tokens/{quote(client_id, safe='')}"
        )
        response.raise_for_status()
        return _response_json(response)
    finally:
        if own:
            http.close()


def main(argv: Sequence[str] | None = None, *, client: httpx.Client | None = None) -> int:
    """Run the CLI; return ``0`` on success and non-zero on request errors."""
    parser = argparse.ArgumentParser(
        description="Provision or revoke Telegram chat bearer tokens via loopback admin."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    issue_parser = subparsers.add_parser("issue", help="Issue a token for a chat id")
    issue_parser.add_argument("chat_id", type=int)
    issue_parser.add_argument("--base-url", default=None)
    issue_parser.add_argument(
        "--no-persist",
        "--print-only",
        dest="no_persist",
        action="store_true",
        help="Do not write the token to the bot token store (stdout JSON only).",
    )
    issue_parser.add_argument(
        "--tokens-path",
        default=None,
        help=f"Bot token store path (default: {DEFAULT_TOKENS_PATH}).",
    )

    revoke_parser = subparsers.add_parser("revoke", help="Revoke a client_id")
    revoke_parser.add_argument("client_id")
    revoke_parser.add_argument("--base-url", default=None)
    revoke_parser.add_argument(
        "--tokens-path",
        default=None,
        help=f"Bot token store path (default: {DEFAULT_TOKENS_PATH}).",
    )

    args = parser.parse_args(argv)
    base_url = str(args.base_url or default_base_url())
    tokens_path = Path(args.tokens_path) if args.tokens_path else DEFAULT_TOKENS_PATH
    try:
        if args.command == "issue":
            chat_id = int(args.chat_id)
            payload = issue_chat_token(base_url, chat_id, client=client)
            if not args.no_persist:
                persist_chat_token(chat_id, payload, tokens_path=tokens_path)
        else:
            payload = revoke_chat_token(base_url, str(args.client_id), client=client)
            if payload.get("revoked") is True:
                remove_local_chat_token(str(args.client_id), tokens_path=tokens_path)
    except (httpx.HTTPError, ValueError, OSError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(payload) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
