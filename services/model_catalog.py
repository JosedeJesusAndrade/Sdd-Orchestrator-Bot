"""Model catalog for the selector: HTTP -> CLI -> aliases fallback.

The catalog answers one question for a conversation: *which models can the
agent run, grouped by provider, and which one is active?* It never raises and
never merges sources: the first source that yields a non-empty list wins.

Sources, in order (MD-02):
  1. :class:`HttpProvidersSource` — v2 ``GET /api/provider`` +
     ``GET /api/model?types=chat`` (fast, complete, provider- and
     model-filtered). Strict filter via :func:`select_models`: provider
     ``activation != "disabled"``, model ``enabled is True``,
     ``status == "active"``, ``type == "chat"`` and ``capabilities.output``
     (list) containing ``"text"``. Server order is preserved (no client sort);
     beta/alpha/deprecated models are intentionally excluded.
  2. :class:`CliModelsSource` — ``opencode models`` (plain ``provider/model``
     lines; v2 removed the verbose flag) off the event loop via
     ``asyncio.to_thread``.
  3. :class:`AliasModelsSource` — the canonical ids of ``MODEL_ALIASES``. Alias
     keys are never exposed as options (MD-03).
  4. Empty snapshot.

Fetched options are cached for :data:`DEFAULT_TTL_SECONDS` (300 s) and
concurrent misses share ONE fetch through an ``asyncio.Lock`` (MD-04). The
``is_default`` flag is recomputed on every ``list()`` from the conversation's
effective model — it is per-key, not per-fetch.

This module is core: it is frontend-free and imports nothing from
``telegram``/``flet``/``frontends``.
"""

from __future__ import annotations

import asyncio
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

from core_config import DEFAULT_MODEL, MODEL_ALIASES, OPENCODE_CMD, resolve_model
from services.opencode_v2.models import select_models
from utils.logging import get_module_logger, log_exception

if TYPE_CHECKING:
    from services.conversation import ConversationKey

logger = get_module_logger(__name__)

#: How long a fetched option set stays fresh, in seconds.
DEFAULT_TTL_SECONDS = 300.0

#: Source labels echoed in :attr:`ModelCatalogSnapshot.source`.
SOURCE_HTTP = "http"
SOURCE_CLI = "cli"
SOURCE_ALIASES = "aliases"
SOURCE_EMPTY = "empty"


# ── DTOs ───────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class ModelOption:
    """One selectable model.

    ``id`` is always the prompt wire format ``providerID/modelID``; ``provider``
    is the provider's display name (fallback: its id) and ``label`` the model's
    display name (fallback: its id).
    """

    id: str
    provider: str
    label: str
    is_default: bool = False


@dataclass(frozen=True)
class ModelGroup:
    """Models of one provider, in provider order."""

    provider: str
    label: str
    options: tuple[ModelOption, ...]


@dataclass(frozen=True)
class ModelCatalogSnapshot:
    """An immutable view of the catalog for one conversation."""

    options: tuple[ModelOption, ...]
    groups: tuple[ModelGroup, ...]
    source: str
    degraded: bool
    fetched_at: datetime


class ProvidersClient(Protocol):
    """The transport the HTTP source needs: the combined v2 catalog payload.

    ``OpenCodeServerClient`` conforms structurally (``{"providers": [...],
    "models": [...]}``), so :class:`HttpProvidersSource` never couples to the
    concrete HTTP client. The selector's public contract lives in
    ``flet_app/data/model_selector`` (``list``), not here.
    """

    async def list_providers(self) -> dict[str, Any]: ...


class ModelSource(Protocol):
    """A fallback source in the chain; ``name`` is its snapshot label."""

    name: str

    async def fetch(self) -> list[ModelOption]: ...


class ModelPreferenceStore(Protocol):
    """The only state the catalog reads (never writes)."""

    async def get_model(self, conversation_id: ConversationKey) -> str: ...


# ── Sources ────────────────────────────────────────────────────────────


class HttpProvidersSource:
    """Primary source: v2 ``/api/provider`` + ``/api/model`` (strict filter)."""

    name = SOURCE_HTTP

    def __init__(self, client: ProvidersClient) -> None:
        self._client = client

    async def fetch(self) -> list[ModelOption]:
        payload = await self._client.list_providers()
        return _options_from_providers(payload)


class CliModelsSource:
    """Fallback: ``opencode models`` plain lines run off the event loop."""

    name = SOURCE_CLI

    def __init__(self, command: str = OPENCODE_CMD, *, timeout: float = 30.0) -> None:
        self._command = command
        self._timeout = timeout

    async def fetch(self) -> list[ModelOption]:
        stdout = await asyncio.to_thread(self._run)
        return _options_from_cli_lines(stdout)

    def _run(self) -> str:
        result = subprocess.run(
            [self._command, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=self._timeout,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"opencode models exited with {result.returncode}")
        return result.stdout


class AliasModelsSource:
    """Last-resort static source: the canonical ids of ``MODEL_ALIASES``.

    Alias *keys* (``pro``, ``flash``, ...) are never options; only the
    ``provider/model`` values are exposed (MD-03). The mapping is read, never
    mutated.
    """

    name = SOURCE_ALIASES

    def __init__(self, aliases: Mapping[str, Mapping[str, str]] | None = None) -> None:
        self._aliases = MODEL_ALIASES if aliases is None else aliases

    async def fetch(self) -> list[ModelOption]:
        options: list[ModelOption] = []
        seen: set[str] = set()
        for aliases in self._aliases.values():
            for canonical in aliases.values():
                if canonical in seen:
                    continue
                provider_id, separator, model_id = canonical.partition("/")
                if not separator or not provider_id or not model_id:
                    continue
                seen.add(canonical)
                options.append(ModelOption(id=canonical, provider=provider_id, label=model_id))
        return options


class SkipSource:
    """A no-op placeholder that preserves the source order (e.g. no client)."""

    name = "skip"

    async def fetch(self) -> list[ModelOption]:
        return []


# ── Catalog ────────────────────────────────────────────────────────────


class OpenCodeModelCatalog:
    """Fallback chain + TTL cache + single-flight for the model selector."""

    def __init__(
        self,
        sources: Sequence[ModelSource],
        store: ModelPreferenceStore,
        *,
        ttl: float = DEFAULT_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._sources = tuple(sources)
        self._store = store
        self._ttl = ttl
        self._clock = clock
        self._lock = asyncio.Lock()
        self._options: tuple[ModelOption, ...] | None = None
        self._source = SOURCE_EMPTY
        self._cached_at = 0.0
        self._fetched_at = datetime.now(UTC)

    async def list(self, key: ConversationKey) -> ModelCatalogSnapshot:
        """Return the catalog for ``key`` (never raises)."""
        options, source, fetched_at = await self._resolve_options()
        return await self._snapshot(key, options, source, fetched_at)

    async def _resolve_options(self) -> tuple[tuple[ModelOption, ...], str, datetime]:
        cached = self._fresh_options()
        if cached is not None:
            return cached

        # Single-flight: everyone that missed the cache waits here, and only
        # the first one fetches; the rest re-check and reuse the fresh value.
        async with self._lock:
            cached = self._fresh_options()
            if cached is not None:
                return cached

            options, source = await self._fetch_chain()
            self._options = options
            self._source = source
            self._cached_at = self._clock()
            self._fetched_at = datetime.now(UTC)
            return options, source, self._fetched_at

    def _fresh_options(self) -> tuple[tuple[ModelOption, ...], str, datetime] | None:
        if self._options is None:
            return None
        if self._clock() - self._cached_at >= self._ttl:
            return None
        return self._options, self._source, self._fetched_at

    async def _fetch_chain(self) -> tuple[tuple[ModelOption, ...], str]:
        """First non-empty source wins; every failure falls through."""
        for source in self._sources:
            try:
                fetched = await source.fetch()
            except Exception:
                log_exception(
                    "model_catalog_source_failed",
                    module=__name__,
                    source=source.name,
                )
                continue
            options = _dedupe(fetched)
            if options:
                return options, source.name
        return (), SOURCE_EMPTY

    async def _snapshot(
        self,
        key: ConversationKey,
        options: tuple[ModelOption, ...],
        source: str,
        fetched_at: datetime,
    ) -> ModelCatalogSnapshot:
        if not options:
            return ModelCatalogSnapshot(
                options=(),
                groups=(),
                source=SOURCE_EMPTY,
                degraded=True,
                fetched_at=fetched_at,
            )

        effective = await self._effective_model(key)
        known = {option.id for option in options}
        if effective in known:
            default_id = effective
        else:
            default_id = options[0].id
            # Exactly one log per snapshot; the stored model is NOT changed.
            logger.warning(
                "Effective model is absent from the catalog; using the first option",
                extra={
                    "event": "model_default_missing",
                    "effective_model": effective,
                    "fallback_model": default_id,
                },
            )

        marked = tuple(replace(option, is_default=option.id == default_id) for option in options)
        return ModelCatalogSnapshot(
            options=marked,
            groups=_group(marked),
            source=source,
            degraded=source != SOURCE_HTTP,
            fetched_at=fetched_at,
        )

    async def _effective_model(self, key: ConversationKey) -> str:
        try:
            stored = await self._store.get_model(key)
        except Exception:
            log_exception("model_catalog_get_model_failed", module=__name__)
            return DEFAULT_MODEL
        return resolve_model(stored or DEFAULT_MODEL)


# ── Parsing / helpers ──────────────────────────────────────────────────


def _options_from_providers(payload: Mapping[str, Any]) -> list[ModelOption]:
    if not isinstance(payload, Mapping):
        return []
    records = select_models(payload.get("providers"), payload.get("models"))
    return [
        ModelOption(id=record.id, provider=record.provider, label=record.label)
        for record in records
    ]


def _options_from_cli_lines(stdout: str) -> list[ModelOption]:
    """Plain ``provider/id`` lines (non-verbose output)."""
    options: list[ModelOption] = []
    seen: set[str] = set()
    for line in stdout.splitlines():
        candidate = line.strip()
        if not candidate or " " in candidate or "\t" in candidate:
            continue
        provider_id, separator, model_id = candidate.partition("/")
        if not separator or not provider_id or not model_id or candidate in seen:
            continue
        seen.add(candidate)
        options.append(ModelOption(id=candidate, provider=provider_id, label=model_id))
    return options


def _dedupe(options: Sequence[ModelOption]) -> tuple[ModelOption, ...]:
    """De-duplicate by id, first wins (MD-03)."""
    seen: set[str] = set()
    result: list[ModelOption] = []
    for option in options:
        if option.id in seen:
            continue
        seen.add(option.id)
        result.append(option)
    return tuple(result)


def _group(options: Sequence[ModelOption]) -> tuple[ModelGroup, ...]:
    """Group by provider display name, preserving first-seen order."""
    order: list[str] = []
    buckets: dict[str, list[ModelOption]] = {}
    for option in options:
        if option.provider not in buckets:
            buckets[option.provider] = []
            order.append(option.provider)
        buckets[option.provider].append(option)
    return tuple(
        ModelGroup(provider=name, label=name, options=tuple(buckets[name])) for name in order
    )
