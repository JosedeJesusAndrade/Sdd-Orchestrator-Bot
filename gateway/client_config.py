"""Client configuration store for the Flet/APK client (R-CFG-01..03, R-FLET-09).

Only the API base URL is persisted here (never secrets): the bearer token lives
in :mod:`gateway.auth`. The file is ``flet_client_config.json`` under the
writable app-data directory when ``FLET_APP_STORAGE_DATA`` is set, or the
development fallback ``data/flet_client_config.json``. Writes are atomic
(``.tmp`` + ``os.replace``) with a best-effort owner-only mode; reads are
tolerant so a missing/corrupt file simply means "not configured yet".

Stdlib only: this module is part of the client closure and must never pull the
server stack.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from gateway.auth import storage_data_dir

#: Default client-config file, relative to the process working directory.
DEFAULT_CONFIG_PATH = Path("data") / "flet_client_config.json"

#: File name inside ``FLET_APP_STORAGE_DATA``.
CONFIG_FILE_NAME = "flet_client_config.json"

#: Best-effort owner-only mode for the config file (advisory on Windows).
_OWNER_ONLY_MODE = 0o600


@dataclass(frozen=True, slots=True)
class ClientConfig:
    """The persisted client configuration (only the API base URL)."""

    api_base_url: str | None = None


def resolve_config_path(env: Mapping[str, str] | None = None) -> Path:
    """Resolve the client-config file: writable app storage or dev fallback."""
    root = storage_data_dir(env)
    if root is not None:
        return root / CONFIG_FILE_NAME
    return DEFAULT_CONFIG_PATH


class LocalConfigStore:
    """Persist and reuse the client configuration in a small JSON file."""

    def __init__(self, path: str | Path = DEFAULT_CONFIG_PATH) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        """The config file path (diagnostics/tests)."""
        return self._path

    def load(self) -> ClientConfig:
        """Return the stored config, or an empty config when absent/corrupt."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return ClientConfig()
        if not isinstance(raw, dict):
            return ClientConfig()
        url = raw.get("api_base_url")
        if not isinstance(url, str):
            return ClientConfig()
        text = url.strip()
        if not text:
            return ClientConfig()
        return ClientConfig(api_base_url=text)

    def save(self, config: ClientConfig) -> None:
        """Persist ``config`` atomically with a best-effort owner-only mode."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        payload: dict[str, object] = {}
        url = (config.api_base_url or "").strip()
        if url:
            payload["api_base_url"] = url
        tmp_path = self._path.with_name(f"{self._path.name}.tmp")
        tmp_path.write_text(json.dumps(payload), encoding="utf-8")
        self._harden(tmp_path)
        os.replace(tmp_path, self._path)

    def clear(self) -> None:
        """Remove the stored config, if any (best effort)."""
        try:
            self._path.unlink()
        except FileNotFoundError:
            return

    @staticmethod
    def _harden(path: Path) -> None:
        """Apply an owner-only mode where the platform honors it (best effort)."""
        try:
            path.chmod(_OWNER_ONLY_MODE)
        except OSError:
            # Windows ignores POSIX modes; hardening is best-effort.
            return


__all__ = [
    "CONFIG_FILE_NAME",
    "DEFAULT_CONFIG_PATH",
    "ClientConfig",
    "LocalConfigStore",
    "resolve_config_path",
]
