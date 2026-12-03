"""In-memory one-time pairing codes (task 3.2 / R-AUTH-01, R-AUTH-02).

An operator requests a short code, the client exchanges it once for a durable
bearer token. Codes are ``secrets.token_hex(3)`` (6 hex chars), live for
``ttl`` seconds (``API_PAIRING_TTL``, default 300 — D-SPEC-02), and are consumed
on first successful exchange. The registry is in memory: a restart simply
invalidates outstanding codes and the operator requests another (design §4).

The code is delivered by the ``POST /v1/pairing/code`` response / bot log; it is
NEVER written to the log in plaintext — only a masked form is logged.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass

from api.tokens import TokenStore, mask_secret
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

#: 3 bytes → 6 hex characters, short enough to type/read from a log line.
_CODE_BYTES = 3


class PairingError(Exception):
    """Raised when a pairing code cannot be exchanged.

    ``reason`` is a stable, non-sensitive label (``unknown``/``used``/``expired``)
    that the router maps to ``401 unauthorized``.
    """

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


@dataclass
class _CodeEntry:
    expires_at: float
    used: bool = False


class PairingStore:
    """Single-use, TTL-bounded pairing codes backed by a :class:`TokenStore`."""

    def __init__(
        self,
        token_store: TokenStore,
        *,
        ttl: int = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token_store = token_store
        self._ttl = ttl
        self._clock = clock
        self._codes: dict[str, _CodeEntry] = {}

    @property
    def ttl(self) -> int:
        return self._ttl

    def issue(self) -> str:
        """Create a fresh one-time code and log its issuance (masked only)."""
        now = self._clock()
        self._purge_expired(now)
        code = self._new_code()
        self._codes[code] = _CodeEntry(expires_at=now + self._ttl)
        logger.info(
            "pairing code issued",
            extra={
                "event": "pairing_code_issued",
                "code_masked": mask_secret(code),
                "expires_in": self._ttl,
            },
        )
        return code

    def exchange(self, code: str) -> tuple[str, str]:
        """Consume ``code`` and mint ``(token, client_id)``.

        Raises:
            PairingError: when the code is unknown, already used, or expired.
        """
        entry = self._codes.get(code)
        if entry is None:
            raise PairingError("unknown")
        now = self._clock()
        if entry.used:
            raise PairingError("used")
        if now >= entry.expires_at:
            del self._codes[code]
            raise PairingError("expired")

        entry.used = True
        token, client_id = self._token_store.issue(label="paired-device")
        logger.info(
            "pairing code exchanged",
            extra={
                "event": "pairing_code_exchanged",
                "client_id_masked": mask_secret(client_id),
            },
        )
        return token, client_id

    # -- internals -----------------------------------------------------

    def _purge_expired(self, now: float) -> None:
        for expired in [code for code, entry in self._codes.items() if now >= entry.expires_at]:
            del self._codes[expired]

    def _new_code(self) -> str:
        while True:
            code = secrets.token_hex(_CODE_BYTES)
            if code not in self._codes:
                return code
