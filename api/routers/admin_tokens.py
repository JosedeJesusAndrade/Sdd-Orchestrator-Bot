"""Loopback admin router for Telegram chat tokens."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.deps import get_token_store
from api.routers._admin import require_admin
from api.schemas import ChatTokenIssueRequest, ChatTokenIssueResponse, RevokeResponse
from api.tokens import TokenStore

router = APIRouter()


@router.post("/admin/chat-tokens", response_model=ChatTokenIssueResponse)
async def issue_chat_token(
    body: ChatTokenIssueRequest,
    request: Request,
    store: Annotated[TokenStore, Depends(get_token_store)],
) -> ChatTokenIssueResponse:
    """Issue a bearer token pinned to ``telegram:{chat_id}`` (loopback only)."""
    require_admin(request)
    identity = f"telegram:{body.chat_id}"
    token, client_id = store.issue(
        label=f"telegram-chat:{body.chat_id}", identity=identity
    )
    return ChatTokenIssueResponse(token=token, client_id=client_id, identity=identity)


@router.delete("/admin/chat-tokens/{client_id}", response_model=RevokeResponse)
async def revoke_chat_token(
    client_id: str,
    request: Request,
    store: Annotated[TokenStore, Depends(get_token_store)],
) -> RevokeResponse:
    """Revoke a chat token; subsequent requests with it return ``401``."""
    require_admin(request)
    return RevokeResponse(revoked=store.revoke(client_id))
