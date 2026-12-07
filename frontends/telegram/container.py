"""AppContainer — explicit, typed dependency injection container.

This is the TELEGRAM composition payload: it exposes the per-chat gateway
factory, the outbound message transport and process metadata. It lives in
``frontends/telegram`` so ``services`` never imports a frontend.

Deliberately SLIM (S1): handlers depend on ``gateway_for`` (the ``GatewayClient``
seam) and never on the concrete core services. Keeping the services out of this
payload closes the DIP backdoor where a future handler could bypass the seam.

All bot dependencies in one dataclass. Immutable after construction.
Injected via PTB's context.application.bot_data["container"].
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from frontends.telegram.bot_port import BotPort
    from frontends.telegram.message_sender import MessageSender
    from gateway.client import GatewayClient


@dataclass
class AppContainer:
    """The Telegram transport + gateway factory + metadata. Handlers receive this."""

    #: Factory that mints the per-chat ``GatewayClient`` (an ``InProcessGateway``
    #: fixed to ``telegram:{chat_id}``). Handlers depend on this, NOT on the core
    #: services (R-TG-01, DIP).
    gateway_for: Callable[[int], GatewayClient]
    message_sender: MessageSender
    bot_port: BotPort
    start_time: float
    allowed_chat_ids: list[int]
    default_model: str
