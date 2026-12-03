"""Single-process guard (task 7.4 / R-RES-02, G8).

The guard is the only thing standing between two processes and one
``sessions.json``. These tests cover same-process re-entry, cross-process
rejection (a real second interpreter), stale-lockfile recovery, and clean
release.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from services.process_guard import (
    LOCKED_CODE,
    SessionStoreLockedError,
    SingleProcessGuard,
)
from tests.seam_support import run_python


def test_acquire_writes_the_pid_and_marks_held(tmp_path: Path) -> None:
    lock = tmp_path / "sessions.json.lock"
    guard = SingleProcessGuard(lock)

    guard.acquire()
    try:
        assert guard.held is True
        assert guard.read_pid() == os.getpid()
    finally:
        guard.release()

    assert guard.held is False
    assert guard.read_pid() is None


def test_context_manager_releases_on_exit(tmp_path: Path) -> None:
    lock = tmp_path / "sessions.json.lock"

    with SingleProcessGuard(lock) as guard:
        assert guard.held is True

    assert guard.held is False


def test_second_guard_in_the_same_process_is_rejected(tmp_path: Path) -> None:
    lock = tmp_path / "sessions.json.lock"

    first = SingleProcessGuard(lock)
    first.acquire()
    try:
        with pytest.raises(SessionStoreLockedError) as exc_info:
            SingleProcessGuard(lock).acquire()
    finally:
        first.release()

    assert LOCKED_CODE in str(exc_info.value)


def test_release_allows_reacquire(tmp_path: Path) -> None:
    lock = tmp_path / "sessions.json.lock"

    first = SingleProcessGuard(lock)
    first.acquire()
    first.release()

    second = SingleProcessGuard(lock)
    second.acquire()
    try:
        assert second.held is True
    finally:
        second.release()


def test_stale_lockfile_without_a_holder_is_acquirable(tmp_path: Path) -> None:
    """Presence of the file is NOT proof of a live holder (crash recovery)."""
    lock = tmp_path / "sessions.json.lock"
    lock.write_text("999999", encoding="utf-8")

    guard = SingleProcessGuard(lock)
    guard.acquire()
    try:
        assert guard.held is True
        assert guard.read_pid() == os.getpid()
    finally:
        guard.release()


def test_second_process_is_rejected(tmp_path: Path) -> None:
    lock = tmp_path / "sessions.json.lock"
    guard = SingleProcessGuard(lock)
    guard.acquire()
    try:
        script = (
            "from services.process_guard import SessionStoreLockedError, SingleProcessGuard\n"
            "try:\n"
            f"    SingleProcessGuard({str(lock)!r}).acquire()\n"
            "except SessionStoreLockedError:\n"
            "    print('locked')\n"
            "else:\n"
            "    print('acquired')\n"
        )
        result = run_python(script)
    finally:
        guard.release()

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "locked"
