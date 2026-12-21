"""Pure model-reference parsing and catalog normalization for OpenCode v2."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, cast

_INVALID_MODEL_MESSAGE = "Modelo inválido: {model!r}. Se esperaba el formato 'provider/model'."


@dataclass(frozen=True)
class NormalizedModel:
    """One selectable model normalized from the v2 provider/model catalogs."""

    id: str
    provider: str
    label: str


def parse_model_ref(model: str) -> dict[str, str]:
    """Parse ``provider/id[#variant]`` into a v2 ``Model.Ref`` body.

    The id may contain slashes (only the first ``/`` separates the provider).
    An optional trailing ``#variant`` is stripped from the id; an empty
    variant suffix is ignored. Invalid forms raise the existing Spanish
    ``ValueError`` before any HTTP call is made.
    """
    provider, separator, remainder = (
        model.partition("/") if isinstance(model, str) else ("", "", "")
    )
    if not separator or not provider.strip() or not remainder.strip():
        raise ValueError(_INVALID_MODEL_MESSAGE.format(model=model))

    model_id = remainder
    variant: str | None = None
    if "#" in model_id:
        base, _sep, raw_variant = model_id.rpartition("#")
        if raw_variant:
            model_id = base
            variant = raw_variant
        else:
            # A dangling '#' is not a variant; strip it if a base remains.
            model_id = base
    if not model_id.strip():
        raise ValueError(_INVALID_MODEL_MESSAGE.format(model=model))

    ref: dict[str, str] = {"providerID": provider, "id": model_id}
    if variant is not None:
        ref["variant"] = variant
    return ref


def _non_empty_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _data_items(payload: object) -> list[Mapping[str, Any]]:
    """Return the dict entries of a ``{location, data}`` payload (or bare list)."""
    raw: object
    if isinstance(payload, Mapping):
        raw = cast(Mapping[str, Any], payload).get("data")
    elif isinstance(payload, list):
        raw = payload
    else:
        return []
    if not isinstance(raw, list):
        return []
    return [cast(Mapping[str, Any], item) for item in raw if isinstance(item, Mapping)]


def _provider_map(providers_payload: object) -> dict[str, str]:
    allowed: dict[str, str] = {}
    for provider in _data_items(providers_payload):
        provider_id = _non_empty_str(provider.get("id"))
        if provider_id is None or provider.get("activation") == "disabled":
            continue
        if provider_id in allowed:
            continue
        display = _non_empty_str(provider.get("name")) or provider_id
        allowed[provider_id] = display
    return allowed


def _select_model(
    model: Mapping[str, Any],
    allowed_providers: Mapping[str, str],
) -> NormalizedModel | None:
    model_id = _non_empty_str(model.get("modelID"))
    provider_id = _non_empty_str(model.get("providerID"))
    if model_id is None or provider_id is None:
        return None
    provider_display = allowed_providers.get(provider_id)
    if provider_display is None:
        return None
    if model.get("enabled") is not True:
        return None
    if model.get("status") != "active":
        return None
    if model.get("type") != "chat":
        return None
    capabilities = model.get("capabilities")
    if not isinstance(capabilities, Mapping):
        return None
    output = cast(Mapping[str, Any], capabilities).get("output")
    if not isinstance(output, list) or "text" not in output:
        return None
    label = _non_empty_str(model.get("name")) or model_id
    return NormalizedModel(
        id=f"{provider_id}/{model_id}",
        provider=provider_display,
        label=label,
    )


def select_models(providers_payload: object, models_payload: object) -> list[NormalizedModel]:
    """Filter and normalize the v2 provider/model catalogs, preserving order.

    Strict filter (spec R-OC2-MODEL-02): provider ``activation != "disabled"``,
    model ``enabled is True``, ``status == "active"``, ``type == "chat"`` and
    ``capabilities.output`` a list containing ``"text"``. Malformed entries are
    skipped defensively; duplicates keep the first occurrence without
    reordering the server order.
    """
    allowed_providers = _provider_map(providers_payload)
    if not allowed_providers:
        return []
    models: list[NormalizedModel] = []
    seen: set[str] = set()
    for model in _data_items(models_payload):
        selected = _select_model(model, allowed_providers)
        if selected is None or selected.id in seen:
            continue
        seen.add(selected.id)
        models.append(selected)
    return models
