"""Workdir explorer router (task 5.8 / R-WORKDIR-01/02/03).

Every service call returns a ``DirectoryListing``/``DirectoryEntry`` OR a typed
``WorkdirFailure``. Routers convert the failure to its §8 envelope (403 for an
escape/forbidden path, 400 for bad input); no path logic lives here.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, Query

from api.deps import ClientIdentity, get_core, require_client
from api.errors import ApiError, api_error_from_workdir
from api.schemas import (
    AncestorsResponse,
    DirectoryEntryOut,
    DirectoryListingOut,
    WorkdirCreateRequest,
    WorkdirPeersResponse,
    WorkdirRenameRequest,
    WorkdirSelectRequest,
    WorkdirSummaryOut,
)
from services.composition import CoreStack
from services.conversation import ConversationKey
from services.workdir_contract import DirectoryEntry, DirectoryListing
from services.workdir_failures import WorkdirFailure

router = APIRouter()


def _entry_or_raise(result: DirectoryEntry | WorkdirFailure) -> DirectoryEntry:
    if isinstance(result, WorkdirFailure):
        raise api_error_from_workdir(result)
    return result


def _listing_or_raise(result: DirectoryListing | WorkdirFailure) -> DirectoryListing:
    if isinstance(result, WorkdirFailure):
        raise api_error_from_workdir(result)
    return result


def _ancestors_or_raise(
    result: tuple[Path, ...] | WorkdirFailure,
) -> tuple[Path, ...]:
    if isinstance(result, WorkdirFailure):
        raise api_error_from_workdir(result)
    return result


def _clean_path(path: str | None) -> str | None:
    """Treat a missing or blank ``path`` query as "use the effective workdir".

    ``None`` (both the omitted and the empty/whitespace-only case) means "fall
    back to the default"; an empty string must never reach ``PathGuard``, where it
    would normalize to the process CWD.
    """
    if path is None:
        return None
    cleaned = path.strip()
    return cleaned or None


async def _resolve_target(
    core: CoreStack, cid: ConversationKey, path: str | None
) -> str:
    """Resolve the effective target path once (O6), preserving F7 defaults.

    A supplied path wins; otherwise the effective workdir is the default,
    exactly as the two explorer reads used to compute inline.
    """
    cleaned = _clean_path(path)
    if cleaned is not None:
        return cleaned
    resolved = await core.effective_workdir.resolve(cid)
    return str(resolved.path)


@router.get("/workdir", response_model=WorkdirSummaryOut)
async def get_workdir(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> WorkdirSummaryOut:
    """Return the current workdir, allowed roots and recent picks."""
    resolved = await core.effective_workdir.resolve(identity.cid)
    current = await core.workdir_service.current(identity.cid)
    recent = await core.workdir_service.recent(identity.cid)
    return WorkdirSummaryOut(
        current=str(current),
        roots=[str(root) for root in core.workdir_service.roots()],
        recent=[str(item) for item in recent],
        workdir=str(resolved.path),
    )


@router.get("/workdir/peers", response_model=WorkdirPeersResponse)
async def workdir_peers(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    session: Annotated[str, Query(min_length=1)],
) -> WorkdirPeersResponse:
    """Return peers sharing ``session``'s resolved workdir (R-WD-01/02).

    Pure 1:1 transport of ``ConversationsService.workdir_peers``: the core owns
    the intersection, self-exclusion and the case-insensitive comparison.
    """
    peers = await core.conversations_service.workdir_peers(identity.cid, session)
    return WorkdirPeersResponse(peers=peers)


@router.get("/workdir/ancestors", response_model=AncestorsResponse)
async def list_ancestors(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    path: Annotated[str | None, Query()] = None,
) -> AncestorsResponse:
    """Return the home → path chain (inclusive) for the explorer breadcrumb."""
    target = await _resolve_target(core, identity.cid, path)
    ancestors = _ancestors_or_raise(await core.workdir_service.ancestors(target))
    return AncestorsResponse(ancestors=[str(ancestor) for ancestor in ancestors])


@router.get("/workdir/list", response_model=DirectoryListingOut)
async def list_directory(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    path: Annotated[str | None, Query()] = None,
) -> DirectoryListingOut:
    """List one directory inside the home perimeter."""
    target = await _resolve_target(core, identity.cid, path)
    listing = _listing_or_raise(await core.workdir_service.list_dir(target))
    return DirectoryListingOut.from_core(listing)


@router.post("/workdir/select", response_model=DirectoryEntryOut)
async def select_workdir(
    body: WorkdirSelectRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> DirectoryEntryOut:
    """Validate and persist ``path`` as the conversation's workdir."""
    entry = _entry_or_raise(await core.workdir_service.select(identity.cid, body.path))
    return DirectoryEntryOut.from_core(entry)


@router.post("/workdir/create", response_model=DirectoryEntryOut)
async def create_workdir(
    body: WorkdirCreateRequest,
    _identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> DirectoryEntryOut:
    """Create a child directory under ``parent``."""
    entry = _entry_or_raise(await core.workdir_service.create_child(body.parent, body.name))
    return DirectoryEntryOut.from_core(entry)


@router.post("/workdir/rename", response_model=DirectoryEntryOut)
async def rename_workdir(
    body: WorkdirRenameRequest,
    _identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> DirectoryEntryOut:
    """Rename the last segment of ``path``."""
    entry = _entry_or_raise(await core.workdir_service.rename(body.path, body.name))
    return DirectoryEntryOut.from_core(entry)


@router.delete("/workdir", response_model=DirectoryEntryOut)
async def delete_workdir(
    _identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    path: Annotated[str, Query()],
) -> DirectoryEntryOut:
    """Delete an EMPTY directory at ``path``; a blank path is rejected (400)."""
    cleaned = _clean_path(path)
    if cleaned is None:
        raise ApiError(400, "workdir_error", "workdir", "path is required")
    entry = _entry_or_raise(await core.workdir_service.delete(cleaned))
    return DirectoryEntryOut.from_core(entry)
