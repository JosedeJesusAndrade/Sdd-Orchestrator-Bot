"""Single-process guard for the shared ``sessions.json`` store (task 7.4 / G8).

``sessions.json`` is protected by an in-process ``asyncio.Lock``; it is not a
multi-process store. This module takes an OS-level exclusive lock on a sidecar
file (``API_LOCK_PATH``, default ``sessions.json.lock``) so two processes can
never operate the same store at once. It is PTB-free and frontend-agnostic: it
only imports ``utils.logging``.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from types import TracebackType
from typing import IO, Any

from utils.logging import get_module_logger

logger = get_module_logger(__name__)

#: Stable machine code used in the failure message (design §5, R-RES-02).
LOCKED_CODE = "session_store_locked"


class SessionStoreLockedError(RuntimeError):
    """Raised when another process already holds the session-store lock."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        super().__init__(
            f"{LOCKED_CODE}: {self.path} is already locked by another process. "
            "Only ONE process may use sessions.json (run bot.py OR api_main.py, "
            "never both)."
        )


def _lock(handle: IO[str]) -> None:
    """Take a non-blocking exclusive lock on the first byte of ``handle``."""
    if sys.platform == "win32":
        msvcrt: Any = importlib.import_module("msvcrt")
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        fcntl: Any = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(handle: IO[str]) -> None:
    """Release the lock previously taken by :func:`_lock`."""
    if sys.platform == "win32":
        msvcrt: Any = importlib.import_module("msvcrt")
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        fcntl: Any = importlib.import_module("fcntl")
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class SingleProcessGuard:
    """Exclusive, PID-bearing lockfile guarding the shared session store.

    The lock is advisory and lives on the open file handle: the OS releases it
    when the process exits, so a lockfile left behind by a crash never blocks the
    next start. The PID written inside is diagnostic only; presence of the file
    is never treated as proof of a live holder.
    """

    #: Absolute keys already held in THIS process. The OS lock is authoritative
    #: across processes; this set makes a second same-process guard deterministic
    #: regardless of platform-specific lock semantics.
    _held_paths: set[str] = set()

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._handle: IO[str] | None = None
        self._path_key: str | None = None

    # -- introspection -------------------------------------------------
    @property
    def held(self) -> bool:
        """True while this guard owns the lock."""
        return self._handle is not None

    def read_pid(self) -> int | None:
        """Return the PID stamped in the lockfile, or ``None`` if unreadable.

        Read through the guard's own locked handle: on Windows a separate open
        of a locked region is denied, but the holder can always read it.
        """
        handle = self._handle
        if handle is None:
            return None
        try:
            handle.seek(0)
            raw = handle.read().strip()
        except OSError:
            return None
        try:
            return int(raw)
        except ValueError:
            return None

    # -- lifecycle -----------------------------------------------------
    def acquire(self) -> None:
        """Take the exclusive lock or raise :class:`SessionStoreLockedError`."""
        if self._handle is not None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        key = str(self.path.resolve())
        if key in self._held_paths:
            raise SessionStoreLockedError(self.path)
        # ``a+`` creates the file without truncating; the OS lock (not the file
        # contents) is the source of truth.
        # The handle OUTLIVES this call (it holds the OS lock until release()),
        # so it is deliberately not wrapped in a ``with`` block.
        handle = open(self.path, "a+", encoding="utf-8")  # noqa: SIM115
        try:
            _lock(handle)
        except OSError as exc:
            handle.close()
            raise SessionStoreLockedError(self.path) from exc
        self._write_pid(handle)
        self._handle = handle
        self._path_key = key
        self._held_paths.add(key)
        logger.info(
            "Single-process guard acquired",
            extra={"event": "single_process_guard_acquired", "path": str(self.path)},
        )

    def release(self) -> None:
        """Release the lock and close the handle. Safe to call twice."""
        handle = self._handle
        if handle is None:
            return
        self._handle = None
        if self._path_key is not None:
            self._held_paths.discard(self._path_key)
            self._path_key = None
        try:
            _unlock(handle)
        except OSError:
            # A failed unlock still closes the fd below; the OS frees the lock
            # when the handle/process goes away.
            logger.warning(
                "Single-process guard unlock failed",
                extra={"event": "single_process_guard_unlock_failed", "path": str(self.path)},
            )
        finally:
            handle.close()
        logger.info(
            "Single-process guard released",
            extra={"event": "single_process_guard_released", "path": str(self.path)},
        )

    # -- context manager ----------------------------------------------
    def __enter__(self) -> SingleProcessGuard:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()

    # -- internals -----------------------------------------------------
    def _write_pid(self, handle: IO[str]) -> None:
        """Best-effort PID stamp; never masks a successful lock acquisition."""
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            os.fsync(handle.fileno())
        except OSError:
            logger.warning(
                "Single-process guard could not write PID",
                extra={"event": "single_process_guard_pid_write_failed", "path": str(self.path)},
            )
