"""The capability Protocols never annotate a ``services.*`` domain type (R-GW-01).

A frontend consumes the seam without importing the core: ``get_type_hints`` of
every capability Protocol (and the composed ``GatewayClient``) must be free of
``services.*`` annotations. This is what keeps DIP/ISP honest at runtime.
"""

from __future__ import annotations

import typing

import pytest

from gateway import client, dto, extras

_CAPABILITY_PROTOCOLS: tuple[type, ...] = (
    client.SidebarCapability,
    client.ConversationsCapability,
    client.PromptsCapability,
    client.EventsCapability,
    client.PermissionsCapability,
    client.ModelsCapability,
    client.SettingsCapability,
    client.WorkdirCapability,
    client.StatusCapability,
    client.IdentityCapability,
    client.GatewayClient,
    client.TurnView,
    client.TurnStrings,
    client.ProgressHandle,
    extras.TelegramExtras,
)


def _type_hints(protocol: type) -> dict[str, object]:
    """Collect class-level and per-method type hints for ``protocol``."""
    localns = {"dto": dto}
    hints: dict[str, object] = dict(typing.get_type_hints(protocol, localns=localns))
    for name, member in vars(protocol).items():
        if name.startswith("__") or not callable(member):
            continue
        hints.update(typing.get_type_hints(member, localns=localns))
    return hints


@pytest.mark.parametrize("protocol", _CAPABILITY_PROTOCOLS, ids=lambda item: item.__name__)
def test_protocol_hints_have_no_services_types(protocol: type) -> None:
    for name, hint in _type_hints(protocol).items():
        rendered = repr(hint)
        assert "services." not in rendered, f"{protocol.__name__}.{name} leaks {rendered}"
