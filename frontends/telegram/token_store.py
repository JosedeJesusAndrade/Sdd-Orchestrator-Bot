"""Per-chat bearer token persistence for the Telegram bot.

The bot stores one provisioned token per allowed Telegram chat in a small JSON
file (``data/telegram_tokens.json`` by default). Writes are atomic
(tmp -> replace). On POSIX the file is hardened to ``0o600``; on Windows
Python's ``chmod`` only toggles the read-only attribute and does not change
ACLs, so owner-only access relies on the file system ACLs (for example the
user profile directory) and hardening is advisory/best-effort. No token is
ever logged.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gateway.auth import TokenProvider
from gateway.errors import GatewayAuthError

#: Default per-chat token file, relative to the process working directory.
DEFAULT_TOKENS_PATH = Path("data") / "telegram_tokens.json"
DEFAULT_CHAT_TOKENS_PATH = DEFAULT_TOKENS_PATH

#: Best-effort owner-only mode for the token file (advisory on Windows).
_OWNER_ONLY_MODE = 0o600


@dataclass(frozen=True, slots=True)
class ChatTokenCredentials:
    """The persisted credentials provisioned for one Telegram chat."""

    token: str
    client_id: str
    identity: str


class ChatTokenStore:
    """Persist and reuse per-chat Telegram bearer tokens in a JSON file."""

    def __init__(self, path: str | Path = DEFAULT_TOKENS_PATH) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """The token file path (diagnostics/tests)."""
        return self._path

    def load(self) -> dict[int, ChatTokenCredentials]:
        """Return stored credentials keyed by chat id; empty when absent/invalid."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        tokens: dict[int, ChatTokenCredentials] = {}
        for raw_chat_id, entry in raw.items():
            try:
                chat_id = int(raw_chat_id)
            except (TypeError, ValueError):
                continue
            if not isinstance(entry, dict):
                continue
            token = entry.get("token")
            client_id = entry.get("client_id")
            if not isinstance(token, str) or not token:
                continue
            if not isinstance(client_id, str) or not client_id:
                continue
            identity = entry.get("identity")
            if not isinstance(identity, str) or not identity:
                identity = f"telegram:{chat_id}"
            tokens[chat_id] = ChatTokenCredentials(
                token=token,
                client_id=client_id,
                identity=identity,
            )
        return tokens

    def save(self, tokens: Mapping[int, ChatTokenCredentials]) -> None:
        """Persist ``tokens`` atomically with a best-effort owner-only mode."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            str(chat_id): {
                "token": credentials.token,
                "client_id": credentials.client_id,
                "identity": credentials.identity,
            }
            for chat_id, credentials in sorted(tokens.items())
        }
        tmp_path = self._path.with_name(f"{self._path.name}.tmp")
        tmp_path.write_text(
            json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8"
        )
        self._harden(tmp_path)
        os.replace(tmp_path, self._path)

    def clear(self) -> None:
        """Remove the stored tokens, if any (best effort)."""
        try:
            self._path.unlink()
        except FileNotFoundError:
            return

    def get(self, chat_id: int) -> ChatTokenCredentials | None:
        """Return the stored credentials for ``chat_id`` or ``None``."""
        return self.load().get(chat_id)

    def token_provider(self, chat_id: int) -> TokenProvider:
        """Return a provider yielding ``chat_id``'s token or raising ``GatewayAuthError``."""

        def provider() -> str:
            credentials = self.get(chat_id)
            if credentials is None:
                raise GatewayAuthError(f"no token provisioned for chat {chat_id}")
            return credentials.token

        return provider

    @staticmethod
    def _harden(path: Path) -> None:
        """Apply ``0o600`` where honored; advisory no-op on Windows (best effort)."""
        try:
            path.chmod(_OWNER_ONLY_MODE)
        except OSError:
            return


__all__ = [
    "DEFAULT_CHAT_TOKENS_PATH",
    "DEFAULT_TOKENS_PATH",
    "ChatTokenCredentials",
    "ChatTokenStore",
]
