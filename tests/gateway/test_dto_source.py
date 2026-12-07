"""TRACER: gateway DTOs are the SAME objects as ``api.schemas`` (R-GW-02/03).

Single source of truth: :mod:`gateway.dto` re-exports/aliases every model from
:mod:`api.schemas`, so the HTTP and in-process adapters can never drift. This
test proves (a) identity — ``gateway.dto.X is api.schemas.X`` — for EVERY DTO and
(b) completeness — a newly added DTO that is not re-exported fails the suite.
"""

from __future__ import annotations

import inspect

import api.schemas as schemas
import gateway.dto as dto
from api.schemas import _ApiModel


def _schema_model_names() -> set[str]:
    """Every public pydantic model defined in ``api.schemas`` (the DTO universe)."""
    names: set[str] = set()
    for name, obj in vars(schemas).items():
        if name.startswith("_") or not inspect.isclass(obj):
            continue
        try:
            is_dto = issubclass(obj, _ApiModel) and obj is not _ApiModel
        except TypeError:  # pragma: no cover - defensive for exotic typing objects
            is_dto = False
        if is_dto:
            names.add(name)
    return names


def test_reexports_every_schema_dto() -> None:
    assert _schema_model_names() == set(dto.__all__), (
        "gateway.dto must re-export every api.schemas DTO (R-PARITY-03)"
    )


def test_every_reexport_is_the_identical_object() -> None:
    for name in dto.__all__:
        assert getattr(dto, name) is getattr(schemas, name), name
