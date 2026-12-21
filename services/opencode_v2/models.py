"""Pure model-reference parsing for the OpenCode v2 wire contract."""

from __future__ import annotations

_INVALID_MODEL_MESSAGE = "Modelo inválido: {model!r}. Se esperaba el formato 'provider/model'."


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
