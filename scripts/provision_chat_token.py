#!/usr/bin/env python3
"""Provision or revoke Telegram chat tokens through the loopback admin API."""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from typing import cast
from urllib.parse import quote

import httpx

_DEFAULT_HOST = "127.0.0.1"
_DEFAULT_PORT = 8000
_DEFAULT_TIMEOUT = 30.0


def default_base_url() -> str:
    """Resolve the API base URL from env, defaulting to loopback."""
    raw = os.getenv("API_BASE_URL", "").strip()
    if raw:
        return raw.rstrip("/")
    host = os.getenv("API_HOST", _DEFAULT_HOST).strip() or _DEFAULT_HOST
    port = os.getenv("API_PORT", str(_DEFAULT_PORT)).strip() or str(_DEFAULT_PORT)
    return f"http://{host}:{port}"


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


def main(
    argv: Sequence[str] | None = None, *, client: httpx.Client | None = None
) -> int:
    """Run the CLI; return ``0`` on success and non-zero on request errors."""
    parser = argparse.ArgumentParser(
        description="Provision or revoke Telegram chat bearer tokens via loopback admin."
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    issue_parser = subparsers.add_parser("issue", help="Issue a token for a chat id")
    issue_parser.add_argument("chat_id", type=int)
    issue_parser.add_argument("--base-url", default=None)

    revoke_parser = subparsers.add_parser("revoke", help="Revoke a client_id")
    revoke_parser.add_argument("client_id")
    revoke_parser.add_argument("--base-url", default=None)

    args = parser.parse_args(argv)
    base_url = str(args.base_url or default_base_url())
    try:
        if args.command == "issue":
            payload = issue_chat_token(base_url, int(args.chat_id), client=client)
        else:
            payload = revoke_chat_token(base_url, str(args.client_id), client=client)
    except (httpx.HTTPError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 1
    sys.stdout.write(json.dumps(payload) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
