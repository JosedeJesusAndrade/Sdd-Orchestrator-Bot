"""Identity migration router (R-ID-01/02).

``POST /v1/identity/migrate`` is the server-side, single-owner migration Flet
calls once after its first pairing: it copies the legacy ``flet:local`` history
into the caller's ``api:{client_id}`` bucket, idempotently and with a backup.
The router is a thin transport — the copy, the no-op rules and the backup live
in :mod:`services.identity_migration`.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from api.deps import ClientIdentity, get_core, require_client
from api.schemas import IdentityMigrateRequest, IdentityMigrateResponse
from services.composition import CoreStack
from services.identity_migration import DEFAULT_MIGRATION_SOURCE, migrate_identity

router = APIRouter()


@router.post("/identity/migrate", response_model=IdentityMigrateResponse)
async def migrate_identity_route(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    body: IdentityMigrateRequest | None = None,
) -> IdentityMigrateResponse:
    """Copy ``source``'s history to this client's key (idempotent, backed up)."""
    source = body.source if body is not None else DEFAULT_MIGRATION_SOURCE
    result = await migrate_identity(
        core.session_store, client_id=identity.client_id, source=source
    )
    return IdentityMigrateResponse(
        migrated=result.migrated,
        outcome=result.outcome,
        sessions=result.sessions_copied,
    )
