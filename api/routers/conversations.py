"""Conversations/sidebar router (task 5.1 / R-CONV-01..07).

Thin transport over ``ConversationsService``, ``SessionService`` and the merged
sidebar reads. ``GET /v1/sidebar`` is the fused snapshot the APK depends on
(O13); the rest are the secondary/debug resources (R-CONV-06).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query

from api.deps import ClientIdentity, get_core, get_session_conv_index, require_client
from api.permission_presenter import SessionConvIndex
from api.schemas import (
    ConversationOpenRequest,
    ConversationRenameRequest,
    ConversationSummaryOut,
    MessageOut,
    OpenConversationResponse,
    SessionInfoOut,
    SidebarSnapshotOut,
)
from services.agent_sessions import is_valid_real_id
from services.composition import CoreStack
from services.conversations_service import ConversationHistoryError
from utils.logging import get_module_logger

logger = get_module_logger(__name__)

router = APIRouter()


@router.get("/sidebar", response_model=SidebarSnapshotOut)
async def get_sidebar(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> SidebarSnapshotOut:
    """Return the fused sidebar snapshot (R-CONV-01, O13)."""
    snapshot = await core.conversations_service.sidebar(identity.cid)
    return SidebarSnapshotOut.from_core(snapshot)


@router.get("/conversations", response_model=list[ConversationSummaryOut])
async def list_conversations(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> list[ConversationSummaryOut]:
    """List root conversations, newest first, capped at ``limit``."""
    summaries = await core.conversations_service.list_conversations(identity.cid)
    return [ConversationSummaryOut.from_core(item) for item in summaries[:limit]]


@router.get("/conversations/{handle}/messages", response_model=list[MessageOut])
async def list_messages(
    handle: str,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    before: Annotated[int | None, Query(ge=0)] = None,
) -> list[MessageOut]:
    """Return messages by handle or ``ses_`` id (R-SESS-04).

    A history outage is ``503`` and an unknown handle is ``404``; a draft with no
    messages is a legitimate ``200 []``.
    """
    try:
        messages = await core.conversations_service.messages(
            identity.cid, handle, limit=limit, before=before
        )
    except ConversationHistoryError:
        # Known history outage → 503 ``history_unavailable`` (R-CONV-07).
        raise
    except Exception:
        # O9: an unexpected error is a bug, not a retryable outage. Log the
        # original and let it map to 500 (never a misleading ``200 []``).
        logger.exception("Unexpected error loading conversation history")
        raise
    return [MessageOut.from_core(message) for message in messages]


@router.post(
    "/conversations/new",
    response_model=SessionInfoOut,
    status_code=201,
)
async def new_conversation(
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
) -> SessionInfoOut:
    """Create and activate the next ``chat-N`` session (R-CONV-03)."""
    session = await core.session_service.new_chat(identity.cid)
    if session.real_id:
        index.register(session.real_id, identity.cid)
    return SessionInfoOut.from_core(session)


@router.post(
    "/conversations/{handle}/open",
    response_model=OpenConversationResponse,
)
async def open_conversation(
    handle: str,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
    index: Annotated[SessionConvIndex, Depends(get_session_conv_index)],
    body: ConversationOpenRequest | None = None,
) -> OpenConversationResponse:
    """Activate a conversation by handle OR ``ses_`` id (R-SESS-04).

    A ``ses_`` id is adopted first when new (compat with the previous flow); a
    handle must already exist. Returns the bot session name that is now active.
    """
    title = body.title if body is not None and body.title is not None else handle
    name = await core.conversations_service.open(identity.cid, handle, title)
    # Register ownership so the permissions listing/reply share ONE source (O4).
    if is_valid_real_id(handle):
        index.register(handle, identity.cid)
    else:
        try:
            resolved = await core.conversations_service.resolve_target(identity.cid, handle)
        except Exception:
            resolved = None
        if resolved is not None and resolved.real_id:
            index.register(resolved.real_id, identity.cid)
    return OpenConversationResponse(name=name)


@router.patch("/conversations/{real_id}", response_model=SessionInfoOut | None)
async def rename_conversation(
    real_id: str,
    body: ConversationRenameRequest,
    identity: Annotated[ClientIdentity, Depends(require_client)],
    core: Annotated[CoreStack, Depends(get_core)],
) -> SessionInfoOut | None:
    """Rename the bot session bound to ``real_id``; unbound -> ``null``."""
    session = await core.session_service.rename(identity.cid, real_id, body.title)
    return SessionInfoOut.from_core(session) if session is not None else None
