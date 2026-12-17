"""AppContainer — explicit, typed dependency injection container.

This is the TELEGRAM composition payload: it exposes the per-chat gateway
factory, the outbound message transport, process metadata and the optional
per-chat HTTP/SSE pipeline factories. It lives in ``frontends/telegram`` so
``services`` never imports a frontend.

Deliberately SLIM (S1): handlers depend on ``gateway_for`` (the ``GatewayClient``
seam) and never on the concrete core services. Keeping the services out of this
payload closes the DIP backdoor where a future handler could bypass the seam.

All bot dependencies in one dataclass. Immutable after construction.
Injected via PTB's context.application.bot_data["container"].
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, cast

if TYPE_CHECKING:
    import httpx
    from telegram import Bot

    from frontends.telegram.bot_port import BotPort
    from frontends.telegram.event_pump import TelegramEventPump
    from frontends.telegram.message_sender import MessageSender, MessageSenderPort
    from frontends.telegram.permission_presenter import TelegramPermissionConsumer
    from frontends.telegram.turn_renderer import TelegramTurnRenderer
    from gateway.auth import TokenProvider
    from gateway.client import GatewayClient, TurnView


class _ConnectivityProbe(Protocol):
    async def get_me(self) -> dict[str, Any]: ...


@dataclass
class AppContainer:
    """The Telegram transport + gateway factory + metadata. Handlers receive this."""

    #: Factory that mints the per-chat ``GatewayClient`` (HTTP in production,
    #: in-process for tests/rollback). Handlers depend on this, NOT on the core
    #: services (R-TG-01, DIP).
    gateway_for: Callable[[int], GatewayClient]
    message_sender: MessageSender
    bot_port: BotPort
    start_time: float
    allowed_chat_ids: list[int]
    default_model: str
    #: Optional metadata-only TurnView factory used by HTTP submits; rendering
    #: then comes from the SSE pipeline. Legacy in-process wiring leaves it unset.
    turn_view_for: Callable[[int], TurnView] | None = None
    #: Optional per-chat bearer token provider (HTTP factory wiring).
    token_provider_for: Callable[[int], TokenProvider] | None = None
    #: Optional per-chat SSE/rendering/permission pipeline factories.
    pump_for: Callable[[int], TelegramEventPump] | None = None
    renderer_for: Callable[[int], TelegramTurnRenderer] | None = None
    permission_consumer_for: Callable[[int], TelegramPermissionConsumer] | None = None


@dataclass
class ChatPipeline:
    """Per-chat HTTP/SSE runtime assembled from the shared adapter pieces."""

    chat_id: int
    renderer: TelegramTurnRenderer
    permissions: TelegramPermissionConsumer
    pump: TelegramEventPump


def resolve_turn_view(container: object, chat_id: int) -> TurnView:
    """Return the TurnView for a handler submit.

    HTTP containers supply a metadata-only view (Telegram copy) while rendering
    comes from SSE. Legacy in-process containers/fakes without the factory keep
    using ``TelegramChatView`` so the InProcess path stays intact.
    """
    factory = getattr(container, "turn_view_for", None)
    if callable(factory):
        value: object = factory(chat_id)
        return cast("TurnView", value)
    sender = getattr(container, "message_sender", None)
    from frontends.telegram.chat_view import TelegramChatView

    return cast("TurnView", TelegramChatView(cast(Any, sender), chat_id))


def http_gateway_factory(
    client: httpx.AsyncClient,
    token_provider_for: Callable[[int], TokenProvider],
    *,
    connectivity_probe: _ConnectivityProbe | None = None,
    update_trigger: Callable[[], None] | None = None,
) -> Callable[[int], GatewayClient]:
    """Build a cached per-chat ``HttpGateway`` factory over a shared client."""

    gateways: dict[int, GatewayClient] = {}

    def _factory(chat_id: int) -> GatewayClient:
        existing = gateways.get(chat_id)
        if existing is not None:
            return existing
        from gateway.http import HttpGateway

        gateway: GatewayClient = HttpGateway(
            client,
            token_provider_for(chat_id),
            connectivity_probe=connectivity_probe,
            update_trigger=update_trigger,
        )
        gateways[chat_id] = gateway
        return gateway

    return _factory


def build_chat_pipeline(
    *,
    chat_id: int,
    gateway: GatewayClient,
    message_sender: MessageSenderPort,
    bot: Bot,
) -> ChatPipeline:
    """Assemble the per-chat pump + turn renderer + permission consumer."""
    from frontends.telegram.event_pump import TelegramEventPump
    from frontends.telegram.permission_presenter import TelegramPermissionConsumer
    from frontends.telegram.turn_renderer import TelegramTurnRenderer

    renderer = TelegramTurnRenderer(message_sender, chat_id)
    permissions = TelegramPermissionConsumer(bot, chat_id)
    pump = TelegramEventPump(
        gateway,
        chat_id=chat_id,
        on_turn=renderer.handle_event,
        on_permission_asked=permissions.handle_asked,
        on_permission_resolved=permissions.handle_resolved,
        on_reconcile=renderer.reconcile,
    )
    return ChatPipeline(
        chat_id=chat_id,
        renderer=renderer,
        permissions=permissions,
        pump=pump,
    )


__all__ = [
    "AppContainer",
    "ChatPipeline",
    "build_chat_pipeline",
    "http_gateway_factory",
    "resolve_turn_view",
]
