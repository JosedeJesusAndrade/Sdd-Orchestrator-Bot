"""Characterization: model catalog v2 split payload + fallback semantics.

Complements ``tests/test_model_catalog.py`` with normalization gaps: strict
v2 filter edges, duplicate suppression, labels/display fallbacks, empty-HTTP
fallback ordering, alias resolution of the effective model, and plain-lines
CLI cleanup (``opencode models`` without ``--verbose``).

Fixture ``V2_CATALOG_PAYLOAD`` mirrors the combined v2 ``GET /api/provider`` +
``GET /api/model?types=chat`` payload consumed by the catalog. The domain
assertions (selected ids, labels, grouping, default, source) remain stable.
"""

from __future__ import annotations

import subprocess
from typing import Any

import pytest

from services.conversation import ConversationKey
from services.model_catalog import (
    CliModelsSource,
    HttpProvidersSource,
    ModelOption,
    OpenCodeModelCatalog,
)
from tests.characterization_fixtures import V2_CATALOG_PAYLOAD, v2_model
from tests.conversation_keys import conv


class _ProvidersClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self._payload = payload
        self.calls = 0

    async def list_providers(self) -> dict[str, Any]:
        self.calls += 1
        return self._payload


class _Store:
    def __init__(self, model: str) -> None:
        self.model = model
        self.set_calls: list[tuple[ConversationKey, str]] = []

    async def get_model(self, conversation_id: ConversationKey) -> str:
        return self.model


class _Source:
    def __init__(self, name: str, options: list[ModelOption]) -> None:
        self.name = name
        self._options = options
        self.calls = 0

    async def fetch(self) -> list[ModelOption]:
        self.calls += 1
        return list(self._options)


def _default_ids(snapshot: Any) -> set[str]:
    return {option.id for option in snapshot.options if option.is_default}


async def test_v2_provider_payload_normalization_and_grouping() -> None:
    payload = {
        "providers": [
            {"id": "deepseek", "name": "DeepSeek", "activation": "enabled"},
            {"id": "second", "activation": "auto"},
            {"name": "No id", "activation": "enabled"},
        ],
        "models": [
            v2_model("flash", "deepseek", name="Flash"),
            v2_model("no-name", "deepseek"),
            v2_model("flash", "deepseek", name="Duplicate"),
            {"modelID": "", "providerID": "deepseek"},
            "not-a-dict",
            v2_model("s2", "second"),
        ],
    }
    catalog = OpenCodeModelCatalog(
        [HttpProvidersSource(_ProvidersClient(payload))],
        _Store("deepseek/flash"),
    )

    snapshot = await catalog.list(conv(1))

    assert [option.id for option in snapshot.options] == [
        "deepseek/flash",
        "deepseek/no-name",
        "second/s2",
    ]
    assert [option.label for option in snapshot.options] == [
        "Flash",
        "no-name",
        "s2",
    ]
    assert [option.provider for option in snapshot.options] == [
        "DeepSeek",
        "DeepSeek",
        "second",
    ]
    assert snapshot.source == "http"
    assert snapshot.degraded is False
    assert [group.provider for group in snapshot.groups] == ["DeepSeek", "second"]
    assert [option.id for option in snapshot.groups[0].options] == [
        "deepseek/flash",
        "deepseek/no-name",
    ]
    assert [option.id for option in snapshot.groups[1].options] == ["second/s2"]
    assert _default_ids(snapshot) == {"deepseek/flash"}


async def test_v2_provider_filter_edge_cases() -> None:
    payload = {
        "providers": [
            {"id": "disabled-provider", "activation": "disabled"},
            {"id": "auto-provider", "activation": "auto"},
            {"id": "missing-activation"},
            {"id": "bad-capabilities", "activation": "enabled"},
        ],
        "models": [
            v2_model("hidden", "disabled-provider"),
            v2_model("a", "auto-provider"),
            v2_model("a", "missing-activation"),
            {
                "modelID": "missing-capabilities",
                "providerID": "bad-capabilities",
                "enabled": True,
                "status": "active",
                "type": "chat",
            },
            v2_model("dict-output", "bad-capabilities", output={"text": True}),
            v2_model("no-text", "bad-capabilities", output=["image"]),
            {
                "modelID": "missing-enabled",
                "providerID": "bad-capabilities",
                "status": "active",
                "type": "chat",
                "capabilities": {"output": ["text"]},
            },
            {
                "modelID": "string-enabled",
                "providerID": "bad-capabilities",
                "enabled": "true",
                "status": "active",
                "type": "chat",
                "capabilities": {"output": ["text"]},
            },
            v2_model("beta", "bad-capabilities", status="beta"),
            v2_model("alpha", "bad-capabilities", status="alpha"),
            v2_model("deprecated", "bad-capabilities", status="deprecated"),
            v2_model("embedding", "bad-capabilities", model_type="embedding"),
            v2_model("bad-enabled", "bad-capabilities", enabled=False),
            v2_model("valid", "bad-capabilities"),
        ],
    }

    options = await HttpProvidersSource(_ProvidersClient(payload)).fetch()

    assert [option.id for option in options] == [
        "auto-provider/a",
        "missing-activation/a",
        "bad-capabilities/valid",
    ]


async def test_empty_http_result_falls_through_and_first_non_empty_source_wins() -> None:
    empty_http = _Source("http", [])
    cli = _Source(
        "cli", [ModelOption(id="deepseek/deepseek-flash", provider="deepseek", label="f")]
    )
    aliases = _Source(
        "aliases", [ModelOption(id="minimax/MiniMax-M3", provider="minimax", label="m")]
    )
    catalog = OpenCodeModelCatalog([empty_http, cli, aliases], _Store("deepseek/deepseek-flash"))

    snapshot = await catalog.list(conv(1))

    assert snapshot.source == "cli"
    assert snapshot.degraded is True
    assert [option.id for option in snapshot.options] == ["deepseek/deepseek-flash"]
    assert empty_http.calls == 1
    assert cli.calls == 1
    assert aliases.calls == 0


async def test_fixture_provider_payload_filters_disabled_providers_and_models() -> None:
    options = await HttpProvidersSource(_ProvidersClient(V2_CATALOG_PAYLOAD)).fetch()

    assert [option.id for option in options] == [
        "deepseek/deepseek-flash",
        "minimax/MiniMax-M3",
    ]
    assert [option.label for option in options] == ["DeepSeek Flash", "MiniMax-M3"]
    assert all(option.provider in {"DeepSeek", "MiniMax"} for option in options)


@pytest.mark.parametrize("stored", ["flash", "deepseek-flash"])
async def test_alias_effective_model_marks_canonical_option_as_default(stored: str) -> None:
    source = _Source(
        "http",
        [
            ModelOption(id="deepseek/deepseek-v4-pro", provider="deepseek", label="Pro"),
            ModelOption(id="deepseek/deepseek-flash", provider="deepseek", label="Flash"),
        ],
    )
    store = _Store(stored)
    catalog = OpenCodeModelCatalog([source], store)

    snapshot = await catalog.list(conv(1))

    assert _default_ids(snapshot) == {"deepseek/deepseek-flash"}
    assert store.set_calls == []


async def test_cli_plain_lines_cleanup_dedupe_and_multi_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = (
        " deepseek/deepseek-flash \n"
        "\n"
        "not-a-model\n"
        "tabbed\tmodel\n"
        "openrouter/vendor/model\n"
        "deepseek/deepseek-flash\n"
    )
    captured: dict[str, Any] = {}

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        captured["args"] = args
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr("services.model_catalog.subprocess.run", fake_run)

    options = await CliModelsSource("opencode").fetch()

    assert captured["args"] == ["opencode", "models"]
    assert "--verbose" not in captured["args"]
    assert [option.id for option in options] == [
        "deepseek/deepseek-flash",
        "openrouter/vendor/model",
    ]
    assert options[1].provider == "openrouter"
    assert options[1].label == "vendor/model"
