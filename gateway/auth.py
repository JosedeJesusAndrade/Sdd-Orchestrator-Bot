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
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Protocol

from gateway.errors import GatewayAuthError

#: Default device-token file, relative to the process working directory.
DEFAULT_TOKEN_PATH = Path("data") / "flet_client.json"

#: Default optional client-state file (resume cursor + pending idempotency key).
DEFAULT_CLIENT_STATE_PATH = Path("data") / "flet_client_state.json"

#: Writable app-data directory exposed by a packaged Flet/APK build.
FLET_APP_STORAGE_DATA_ENV = "FLET_APP_STORAGE_DATA"

#: Best-effort owner-only mode for the token file (advisory on Windows).
_OWNER_ONLY_MODE = 0o600


def storage_data_dir(env: Mapping[str, str] | None = None) -> Path | None:
    """Return the packaged app-data directory, or ``None`` in dev.

    On Android the app bundle is read-only; Flet exposes a writable private
    directory through ``FLET_APP_STORAGE_DATA``. An unset or blank value keeps
    the development fallback. ``env`` defaults to ``os.environ`` and is
    injectable for hermetic tests and path resolution helpers.
    """
    source = os.environ if env is None else env
    raw = source.get(FLET_APP_STORAGE_DATA_ENV)
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    return Path(text)


def resolve_token_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the device-token file: writable app storage or dev fallback."""
    root = storage_data_dir(env)
    if root is not None:
        return root / "flet_client.json"
    return DEFAULT_TOKEN_PATH


def resolve_client_state_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the optional resume/retry state file next to the token file."""
    root = storage_data_dir(env)
    if root is not None:
        return root / "flet_client_state.json"
    return DEFAULT_CLIENT_STATE_PATH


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


@dataclass(frozen=True, slots=True)
class ClientState:
    """Optional client-side resume cursor and pending idempotency key."""

    last_event_id: int | None = None
    pending_client_msg_id: str | None = None
    pending_text: str | None = None
    pending_session: str | None = None


class LocalClientStateStore:
    """Persist optional resume/retry state in the writable app storage dir."""

    def __init__(self, path: str | Path = DEFAULT_CLIENT_STATE_PATH) -> None:
        self._path = Path(path)
        self._cache: ClientState | None = None

    @property
    def path(self) -> Path:
        """The client-state file path (diagnostics/tests)."""
        return self._path

    def _current(self) -> ClientState:
        if self._cache is None:
            self._cache = self._read_from_disk()
        return self._cache

    def _read_from_disk(self) -> ClientState:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return ClientState()
        if not isinstance(raw, dict):
            return ClientState()
        last_event_id = raw.get("last_event_id")
        if (
            isinstance(last_event_id, bool)
            or not isinstance(last_event_id, int)
            or last_event_id < 0
        ):
            last_event_id = None
        pending_id = raw.get("pending_client_msg_id")
        pending_text = raw.get("pending_text")
        pending_session = raw.get("pending_session")
        return ClientState(
            last_event_id=last_event_id,
            pending_client_msg_id=(
                pending_id if isinstance(pending_id, str) and pending_id else None
            ),
            pending_text=pending_text if isinstance(pending_text, str) else None,
            pending_session=(
                pending_session if isinstance(pending_session, str) else None
            ),
        )

    def load(self) -> ClientState:
        """Return the cached state (loaded from disk once when absent/corrupt)."""
        return self._current()

    def save(self, state: ClientState) -> None:
        """Persist ``state`` atomically with best-effort owner-only mode."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, object] = {}
        if state.last_event_id is not None:
            payload["last_event_id"] = state.last_event_id
        if state.pending_client_msg_id is not None:
            payload["pending_client_msg_id"] = state.pending_client_msg_id
        if state.pending_text is not None:
            payload["pending_text"] = state.pending_text
        if state.pending_session is not None:
            payload["pending_session"] = state.pending_session
        tmp_path = self._path.with_name(f"{self._path.name}.tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        LocalTokenStore._harden(tmp_path)
        os.replace(tmp_path, self._path)
        self._cache = state

    def set_last_event_id(self, event_id: int) -> None:
        """Persist the resume cursor when it advances (no disk reload)."""
        current = self._current()
        if current.last_event_id == event_id:
            return
        self.save(replace(current, last_event_id=event_id))

    def clear_last_event_id(self) -> None:
        """Forget the persisted resume cursor (resync/auth changes).

        Other pending-send fields are preserved. Missing or corrupt files are
        tolerated and leave the in-memory cache without a cursor.
        """
        current = self._current()
        if current.last_event_id is None:
            return
        self.save(replace(current, last_event_id=None))

    def save_pending_send(
        self, client_msg_id: str, text: str, session: str
    ) -> None:
        """Remember the idempotency key of an in-flight logical send."""
        current = self._current()
        self.save(
            replace(
                current,
                pending_client_msg_id=client_msg_id,
                pending_text=text,
                pending_session=session,
            )
        )

    def clear_pending_send(self) -> None:
        """Forget the pending send once the turn has been accepted."""
        current = self._current()
        if (
            current.pending_client_msg_id is None
            and current.pending_text is None
            and current.pending_session is None
        ):
            return
        self.save(
            replace(
                current,
                pending_client_msg_id=None,
                pending_text=None,
                pending_session=None,
            )
        )


def static_token_provider(token: str) -> TokenProvider:
    """Return a provider yielding a fixed ``token`` (tests / preseeded setups)."""

    def provider() -> str:
        return token

    return provider


def credentials_provider(credentials: ClientCredentials) -> TokenProvider:
    """Return a provider bound to ``credentials`` (no disk access)."""
    return static_token_provider(credentials.token)


__all__ = [
    "DEFAULT_CLIENT_STATE_PATH",
    "DEFAULT_TOKEN_PATH",
    "FLET_APP_STORAGE_DATA_ENV",
    "ClientCredentials",
    "ClientState",
    "LocalClientStateStore",
    "LocalTokenStore",
    "TokenProvider",
    "credentials_provider",
    "resolve_client_state_path",
    "resolve_token_path",
    "static_token_provider",
    "storage_data_dir",
]
