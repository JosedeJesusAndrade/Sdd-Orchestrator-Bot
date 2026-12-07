"""Device-token handling for the Flet HTTP client (R-FLET-09).

Flet authenticates with a bearer token obtained ONCE by pairing (see
:mod:`gateway.pairing`) and persisted on the device. This module owns that
persistence and the ``TokenProvider`` seam the HTTP adapter calls before every
request (including the SSE connection):

* :class:`TokenProvider` — a callable returning the current bearer token.
* :class:`LocalTokenStore` — a tiny JSON file (``data/flet_client.json`` by
  default) holding ``{token, client_id}``. Written atomically (tmp -> replace)
  with a best-effort ``0o600`` mode; on Windows the mode is advisory and the
  stricter secure-storage hardening is deferred to the APK.

Importing this module never touches the API/core/engine: it is stdlib only.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from gateway.errors import GatewayAuthError

#: Default device-token file, relative to the process working directory.
DEFAULT_TOKEN_PATH = Path("data") / "flet_client.json"

#: Best-effort owner-only mode for the token file (advisory on Windows).
_OWNER_ONLY_MODE = 0o600


class TokenProvider(Protocol):
    """Returns the bearer token for the next request (or raises on absence)."""

    def __call__(self) -> str: ...


@dataclass(frozen=True, slots=True)
class ClientCredentials:
    """The persisted device identity obtained from pairing."""

    token: str
    client_id: str


class LocalTokenStore:
    """Persist and reuse the paired device token in a small JSON file."""

    def __init__(self, path: str | Path = DEFAULT_TOKEN_PATH) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """The token file path (diagnostics/tests)."""
        return self._path

    def load(self) -> ClientCredentials | None:
        """Return the stored credentials, or ``None`` when absent/unreadable."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        if not isinstance(raw, dict):
            return None
        token = raw.get("token")
        client_id = raw.get("client_id")
        if not isinstance(token, str) or not token:
            return None
        if not isinstance(client_id, str) or not client_id:
            return None
        return ClientCredentials(token=token, client_id=client_id)

    def save(self, credentials: ClientCredentials) -> None:
        """Persist ``credentials`` atomically with a best-effort owner-only mode."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"token": credentials.token, "client_id": credentials.client_id}
        tmp_path = self._path.with_name(f"{self._path.name}.tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        self._harden(tmp_path)
        os.replace(tmp_path, self._path)

    def clear(self) -> None:
        """Remove the stored token, if any (best effort)."""
        try:
            self._path.unlink()
        except FileNotFoundError:
            return

    def token_provider(self) -> TokenProvider:
        """Return a provider that yields the stored token or raises ``401``."""

        def provider() -> str:
            credentials = self.load()
            if credentials is None:
                raise GatewayAuthError("no device token; pairing required")
            return credentials.token

        return provider

    @staticmethod
    def _harden(path: Path) -> None:
        """Apply an owner-only mode where the platform honors it (best effort)."""
        try:
            path.chmod(_OWNER_ONLY_MODE)
        except OSError:
            # Windows ignores POSIX modes; secure storage is deferred to the APK.
            return


def static_token_provider(token: str) -> TokenProvider:
    """Return a provider yielding a fixed ``token`` (tests / preseeded setups)."""

    def provider() -> str:
        return token

    return provider


def credentials_provider(credentials: ClientCredentials) -> TokenProvider:
    """Return a provider bound to ``credentials`` (no disk access)."""
    return static_token_provider(credentials.token)


__all__ = [
    "DEFAULT_TOKEN_PATH",
    "ClientCredentials",
    "LocalTokenStore",
    "TokenProvider",
    "credentials_provider",
    "static_token_provider",
]
