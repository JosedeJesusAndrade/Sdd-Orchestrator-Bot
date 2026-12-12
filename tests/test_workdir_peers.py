"""Tests for ``ConversationsService.workdir_peers`` (R-WORKDIR-01)."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from services.conversations_service import ConversationsService
from tests.conversation_keys import conv


class _Prompt:
    """Reports the sessions with a turn in flight for the conversation."""

    def __init__(self, sessions: set[str], *, reserved: set[str] | None = None) -> None:
        self._sessions = frozenset(sessions)
        self._reserved = frozenset(reserved or set())

    def running_sessions(self, conversation_id: Any) -> frozenset[str]:
        return self._sessions

    def active_session_names(self, conversation_id: Any) -> frozenset[str]:
        return self._sessions | self._reserved


class _Workdir:
    """Maps a session handle to its resolved workdir path."""

    def __init__(self, mapping: dict[str, str], *, fail: set[str] | None = None) -> None:
        self._mapping = mapping
        self._fail = fail or set()
        self.calls: list[str] = []

    async def resolve_for(self, conversation_id: Any, session_name: str) -> Any:
        self.calls.append(session_name)
        if session_name in self._fail:
            raise RuntimeError("resolver blew up")
        return SimpleNamespace(path=Path(self._mapping[session_name]))


def _service(prompt: _Prompt | None, workdir: _Workdir | None) -> ConversationsService:
    return ConversationsService(
        agent_sessions=cast(Any, object()),
        session_service=cast(Any, object()),
        session_store=cast(Any, object()),
        effective_workdir=cast(Any, workdir),
        prompt_service=cast(Any, prompt),
    )


async def test_same_workdir_session_is_a_peer() -> None:
    prompt = _Prompt({"chat-1", "chat-2"})
    workdir = _Workdir({"chat-1": r"C:\repo", "chat-2": r"C:\repo"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == ["chat-2"]


async def test_different_workdir_is_not_a_peer() -> None:
    prompt = _Prompt({"chat-1", "chat-3"})
    workdir = _Workdir({"chat-1": r"C:\repo", "chat-3": r"D:\other"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == []


async def test_the_named_session_is_always_excluded() -> None:
    prompt = _Prompt({"chat-1", "chat-2"})
    workdir = _Workdir({"chat-1": r"C:\repo", "chat-2": r"C:\repo"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-2")

    assert "chat-2" not in peers
    assert peers == ["chat-1"]


async def test_no_running_peers_returns_empty() -> None:
    prompt = _Prompt({"chat-1"})
    workdir = _Workdir({"chat-1": r"C:\repo"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == []


@pytest.mark.skipif(os.name != "nt", reason="Windows case-insensitive path semantics")
async def test_case_only_difference_matches_on_windows() -> None:
    prompt = _Prompt({"chat-1", "chat-2"})
    workdir = _Workdir({"chat-1": r"C:\Repo", "chat-2": r"c:\repo"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == ["chat-2"]


async def test_a_peer_resolution_failure_is_skipped() -> None:
    prompt = _Prompt({"chat-1", "chat-2", "chat-3"})
    workdir = _Workdir(
        {"chat-1": r"C:\repo", "chat-2": r"C:\repo", "chat-3": r"C:\repo"},
        fail={"chat-2"},
    )

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == ["chat-3"]


async def test_missing_resolver_returns_empty() -> None:
    prompt = _Prompt({"chat-1", "chat-2"})

    peers = await _service(prompt, None).workdir_peers(conv(1), "chat-1")

    assert peers == []


async def test_missing_prompt_service_returns_empty() -> None:
    workdir = _Workdir({"chat-1": r"C:\repo"})

    peers = await _service(None, workdir).workdir_peers(conv(1), "chat-1")

    assert peers == []


async def test_a_reserved_not_yet_running_turn_counts_as_a_peer() -> None:
    """A just-accepted (reserved) peer must already trigger the warning."""
    # chat-2 is reserved but NOT running yet: ``running_sessions`` excludes it.
    prompt = _Prompt({"chat-1"}, reserved={"chat-2"})
    workdir = _Workdir({"chat-1": r"C:\repo", "chat-2": r"C:\repo"})

    peers = await _service(prompt, workdir).workdir_peers(conv(1), "chat-1")

    assert prompt.running_sessions(conv(1)) == frozenset({"chat-1"})
    assert peers == ["chat-2"]
