"""``GET /v1/workdir/peers`` — 1:1 transport of ``workdir_peers`` (R-WD-01/02).

The route delegates to ``ConversationsService.workdir_peers`` (no recomputation).
These tests drive the REAL service through the HTTP boundary with a fake
``prompt_service`` (active-turn reservation set) and a fake ``effective_workdir``
(per-session resolved path), proving same-workdir peers, self-exclusion and the
case-insensitive comparison the core owns.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, cast

import pytest

from services.conversation import ConversationKey
from services.conversations_service import ConversationsService
from services.effective_workdir import WorkdirResolution, WorkdirSource
from tests.api.support import auth, build_client, fake_core


class _ActiveTurns:
    """Stands in for ``PromptService.active_session_names`` (running ∪ reserved)."""

    def __init__(self, names: set[str]) -> None:
        self._names = names

    def active_session_names(self, _cid: ConversationKey) -> frozenset[str]:
        return frozenset(self._names)


class _WorkdirBySession:
    """Stands in for ``EffectiveWorkdir.resolve_for`` (one path per session)."""

    def __init__(self, mapping: dict[str, Path]) -> None:
        self._mapping = mapping

    async def resolve_for(
        self, _cid: ConversationKey, name: str
    ) -> WorkdirResolution:
        return WorkdirResolution(
            path=self._mapping[name], source=WorkdirSource.SETTING, mismatch=False
        )


def _service(active: set[str], mapping: dict[str, Path]) -> ConversationsService:
    # Only prompt_service + effective_workdir participate in workdir_peers.
    return ConversationsService(
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        effective_workdir=cast(Any, _WorkdirBySession(mapping)),
        prompt_service=cast(Any, _ActiveTurns(active)),
    )


def test_returns_peer_sharing_workdir_and_excludes_self(tmp_path: Path) -> None:
    service = _service(
        {"A", "B", "C"},
        {
            "A": Path("C:/work/proj"),
            "B": Path("C:/work/proj"),
            "C": Path("C:/other"),
        },
    )
    client, _store, token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.get("/v1/workdir/peers?session=A", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {"peers": ["B"]}


def test_own_session_is_never_listed(tmp_path: Path) -> None:
    service = _service({"A"}, {"A": Path("C:/work/proj")})
    client, _store, token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.get("/v1/workdir/peers?session=A", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {"peers": []}


@pytest.mark.skipif(
    os.name != "nt", reason="os.path.normcase is case-insensitive on Windows only"
)
def test_case_only_workdir_difference_counts_as_peer(tmp_path: Path) -> None:
    service = _service(
        {"A", "B"},
        {
            "A": Path("C:/Work/Proj"),
            "B": Path("c:/work/proj"),
        },
    )
    client, _store, token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.get("/v1/workdir/peers?session=A", headers=auth(token))

    assert response.status_code == 200
    assert response.json() == {"peers": ["B"]}


def test_requires_auth(tmp_path: Path) -> None:
    service = _service({"A"}, {"A": Path("C:/work/proj")})
    client, _store, _token, _cid = build_client(
        fake_core(conversations_service=service), tmp_path
    )
    with client:
        response = client.get("/v1/workdir/peers?session=A")

    assert response.status_code == 401
