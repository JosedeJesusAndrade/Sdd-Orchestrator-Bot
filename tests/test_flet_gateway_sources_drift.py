"""Anti-drift guard for the Flet DTO -> core-dataclass mapping (verify S2).

``flet_app/data/gateway_sources.py`` re-projects the gateway DTOs back into the
core dataclasses the untouched controllers render. That is a SECOND mapping
surface (distinct from ``test_dto_source``, which pins ``api.schemas`` <-> DTOs),
so a field change on either side could silently drift.

For every full mapping this test proves, from the function's AST:

* every target dataclass field is sourced from the DTO (no unmapped field, so a
  new defaulted dataclass field cannot slip through silently);
* the mapping reads ONLY fields that exist on the DTO (no stale/typo'd field);
* the dataclass fields are a subset of the DTO fields (nothing unmappable).

A rename/removal on either side fails the suite instead of drifting at runtime.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
import textwrap
from collections.abc import Callable
from typing import Any

import pytest

from flet_app.data import gateway_sources as gs
from gateway import dto
from services.agent_sessions import ConversationSummary, Message
from services.model_catalog import ModelCatalogSnapshot, ModelGroup, ModelOption
from services.session_store import SessionInfo
from services.status_service import StatusSnapshot
from services.workdir_contract import DirectoryEntry, DirectoryListing

_MAPPINGS: list[tuple[Callable[[Any], Any], type[Any], type[Any]]] = [
    (gs._summary, dto.ConversationSummaryOut, ConversationSummary),
    (gs._session_info, dto.SessionInfoOut, SessionInfo),
    (gs._message, dto.MessageOut, Message),
    (gs._status, dto.StatusSnapshotOut, StatusSnapshot),
    (gs._model_snapshot, dto.ModelCatalogSnapshotOut, ModelCatalogSnapshot),
    (gs._model_option, dto.ModelOptionOut, ModelOption),
    (gs._model_group, dto.ModelGroupOut, ModelGroup),
    (gs._entry, dto.DirectoryEntryOut, DirectoryEntry),
    (gs._listing, dto.DirectoryListingOut, DirectoryListing),
]


def _attrs_read_on_first_param(func: Callable[[Any], Any]) -> set[str]:
    """Every ``param.attr`` read in ``func`` (the DTO fields it consumes)."""
    source = textwrap.dedent(inspect.getsource(func))
    function = ast.parse(source).body[0]
    assert isinstance(function, ast.FunctionDef)
    param = function.args.args[0].arg
    attrs: set[str] = set()
    for node in ast.walk(function):
        if (
            isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == param
        ):
            attrs.add(node.attr)
    return attrs


@pytest.mark.parametrize(
    ("func", "dto_cls", "dataclass_cls"),
    _MAPPINGS,
    ids=[f"{func.__name__}" for func, _, _ in _MAPPINGS],
)
def test_mapping_fields_match_the_dataclass(
    func: Callable[[Any], Any], dto_cls: type[Any], dataclass_cls: type[Any]
) -> None:
    dto_fields = set(dto_cls.model_fields)
    dataclass_fields = {field.name for field in dataclasses.fields(dataclass_cls)}
    read = _attrs_read_on_first_param(func)

    assert dataclass_fields <= dto_fields, (
        f"{dataclass_cls.__name__} has fields missing from {dto_cls.__name__}: "
        f"{sorted(dataclass_fields - dto_fields)}"
    )
    assert read == dataclass_fields, (
        f"{func.__name__} must map exactly {sorted(dataclass_fields)}; "
        f"missing={sorted(dataclass_fields - read)} extra={sorted(read - dataclass_fields)}"
    )
