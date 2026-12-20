"""TRACER: gateway DTOs are the SAME objects as the contracts leaf (R-GW-02/03).

Single source of truth: the DTOs are defined once in :mod:`contracts.schemas`.
:mod:`gateway.dto` and :mod:`api.schemas` both re-export those *identical*
objects, so the HTTP transport, the in-process adapter and the packaged client
can never drift (R-PARITY-03, R-DEP-02). This test proves:

* completeness — the DTO universe equals ``gateway.dto.__all__``;
* triple identity — ``gateway.dto.X is contracts.schemas.X is api.schemas.X``;
* single definition — every DTO's ``__module__`` is ``contracts.schemas``;
* the base model and helper functions stay reachable via ``api.schemas``.
"""

from __future__ import annotations

import inspect
from typing import Any

import api.schemas as api_schemas
import contracts.schemas as contract_schemas
import gateway.dto as dto
from contracts.schemas import _ApiModel


def _schema_model_names(module: Any) -> set[str]:
    """Every public pydantic model defined in ``module`` (the DTO universe)."""
    names: set[str] = set()
    for name, obj in vars(module).items():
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
    universe = _schema_model_names(contract_schemas)
    assert universe == set(dto.__all__), (
        "gateway.dto must re-export every contracts.schemas DTO (R-PARITY-03)"
    )
    assert universe <= set(api_schemas.__all__), (
        "api.schemas must re-export every contracts.schemas DTO (R-DEP-02)"
    )
    assert universe <= set(contract_schemas.__all__), (
        "contracts.schemas.__all__ must list every DTO"
    )


def test_every_reexport_is_the_identical_object() -> None:
    for name in dto.__all__:
        gateway_obj = getattr(dto, name)
        leaf_obj = getattr(contract_schemas, name)
        api_obj = getattr(api_schemas, name)
        assert gateway_obj is leaf_obj is api_obj, name


def test_dtos_are_defined_in_the_contracts_leaf() -> None:
    for name in dto.__all__:
        assert getattr(dto, name).__module__ == "contracts.schemas", name


def test_api_schemas_reexports_base_model_and_helpers() -> None:
    assert api_schemas._ApiModel is contract_schemas._ApiModel
    for helper in (
        "_iso_utc",
        "_epoch_seconds",
        "epoch_to_dt",
        "epoch_to_iso_utc",
        "_workdir_project_error_out",
        "Reply",
        "UtcDateTime",
    ):
        assert getattr(api_schemas, helper) is getattr(contract_schemas, helper), helper
