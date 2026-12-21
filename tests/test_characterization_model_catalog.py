"""Characterization: model catalog v1 provider payload + fallback semantics.

Complements ``tests/test_model_catalog.py`` with normalization gaps: model key
vs ``id``/``providerID`` fallbacks, duplicate suppression, strict filter edge
cases, empty-HTTP fallback ordering, alias resolution of the effective model,
and plain-lines CLI cleanup.

Fixture ``V1_PROVIDERS_PAYLOAD`` mirrors the v1 ``GET /config/providers``
shape. The v2 migration replaces the payload shape; these domain assertions
(selected ids, labels, grouping, default, source) must remain stable.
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
from tests.characterization_fixtures import V1_PROVIDERS_PAYLOAD, v1_model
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


async def test_v1_provider_payload_normalization_and_grouping() -> None:
    payload = {
        "providers": [
            {
                "id": "deepseek",
                "name": "DeepSeek",
                "models": {
                    "flash-key": {
                        "id": "flash",
                        "providerID": "deepseek",
                        "name": "Flash",
                        "status": "active",
                        "capabilities": {"output": {"text": True}},
                    },
                    "model-without-id": {
                        "providerID": "deepseek",
                        "status": "active",
                        "capabilities": {"output": {"text": True}},
                    },
                    "aliased-provider": {
                        "id": "nn",
                        "providerID": "other-provider",
                        "status": "active",
                        "capabilities": {"output": {"text": True}},
                    },
                },
            },
            {
                "id": "second",
                "name": "Second",
                "models": {
                    "flash": {
                        "id": "flash",
                        "providerID": "deepseek",
                        "name": "Duplicate",
                        "status": "active",
                        "capabilities": {"output": {"text": True}},
                    },
                    "not-a-dict": "ignored",
                },
            },
            {"name": "No id", "models": {"x": v1_model("x", "noid")}},
            {"id": "no-models", "models": []},
        ],
        "default": {"deepseek": "flash"},
    }
    catalog = OpenCodeModelCatalog(
        [HttpProvidersSource(_ProvidersClient(payload))],
        _Store("deepseek/flash"),
    )

    snapshot = await catalog.list(conv(1))

    assert [option.id for option in snapshot.options] == [
        "deepseek/flash",
        "deepseek/model-without-id",
        "other-provider/nn",
    ]
    assert [option.label for option in snapshot.options] == [
        "Flash",
        "model-without-id",
        "nn",
    ]
    assert [option.provider for option in snapshot.options] == [
        "DeepSeek",
        "DeepSeek",
        "DeepSeek",
    ]
    assert snapshot.source == "http"
    assert snapshot.degraded is False
    assert [group.provider for group in snapshot.groups] == ["DeepSeek"]
    assert [option.id for option in snapshot.groups[0].options] == [
        "deepseek/flash",
        "deepseek/model-without-id",
        "other-provider/nn",
    ]
    assert _default_ids(snapshot) == {"deepseek/flash"}


async def test_v1_provider_filter_edge_cases() -> None:
    payload = {
        "providers": [
            {
                "id": "env-drop",
                "source": "env",
                "key": "sk-x",
                "models": {"a": v1_model("a", "env-drop")},
            },
            {
                "id": "keyed",
                "source": "config",
                "key": "sk-real",
                "options": {"apiKey": ""},
                "models": {"a": v1_model("a", "keyed")},
            },
            {
                "id": "options-not-dict",
                "source": "config",
                "options": "bad",
                "models": {"a": v1_model("a", "options-not-dict")},
            },
            {
                "id": "bad-capabilities",
                "source": "config",
                "key": "sk",
                "models": {
                    "missing": {
                        "id": "missing",
                        "providerID": "bad-capabilities",
                        "status": "active",
                    },
                    "output-missing": {
                        "id": "output-missing",
                        "providerID": "bad-capabilities",
                        "status": "active",
                        "capabilities": {},
                    },
                    "output-not-dict": {
                        "id": "output-not-dict",
                        "providerID": "bad-capabilities",
                        "status": "active",
                        "capabilities": {"output": ["text"]},
                    },
                    "text-string": {
                        "id": "text-string",
                        "providerID": "bad-capabilities",
                        "status": "active",
                        "capabilities": {"output": {"text": "true"}},
                    },
                    "text-int": {
                        "id": "text-int",
                        "providerID": "bad-capabilities",
                        "status": "active",
                        "capabilities": {"output": {"text": 1}},
                    },
                },
            },
        ]
    }

    options = await HttpProvidersSource(_ProvidersClient(payload)).fetch()

    assert [option.id for option in options] == [
        "keyed/a",
        "options-not-dict/a",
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


async def test_fixture_provider_payload_filters_env_and_ghost_providers() -> None:
    options = await HttpProvidersSource(_ProvidersClient(V1_PROVIDERS_PAYLOAD)).fetch()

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

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr("services.model_catalog.subprocess.run", fake_run)

    options = await CliModelsSource("opencode").fetch()

    assert [option.id for option in options] == [
        "deepseek/deepseek-flash",
        "openrouter/vendor/model",
    ]
    assert options[1].provider == "openrouter"
    assert options[1].label == "vendor/model"
