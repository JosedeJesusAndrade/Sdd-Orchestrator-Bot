"""Hand-rolled Prometheus metrics registry (task 8.4 / R-OBS-04 / ADR-3).

A tiny, dependency-free implementation of the Prometheus *text* exposition
format (:class:`Counter`, :class:`Gauge`, :class:`Histogram` with fixed buckets).
ADR-3 rejects ``prometheus_client`` for v1: the metric set is small and has fixed
cardinality, and the text format is trivial to emit. The registry owns every
metric named in design §7 so a single ``render()`` produces the ``/metrics``
payload.

Rendering follows the exposition format: one ``# HELP`` + ``# TYPE`` block per
family, then one sample line per (label-set, value). Histograms render cumulative
``_bucket{le=...}`` lines, ``_sum`` and ``_count``. Metrics with no samples still
render their ``# TYPE`` line so the family name is always discoverable.
"""

from __future__ import annotations

from typing import Final

#: HTTP latency buckets (seconds) — design §7 / R-OBS-04.
DEFAULT_HTTP_DURATION_BUCKETS: Final[tuple[float, ...]] = (0.01, 0.05, 0.1, 0.5, 1.0, 5.0)
#: Prompt/permission latency buckets (seconds) — design §7 / R-OBS-04.
DEFAULT_LATENCY_BUCKETS: Final[tuple[float, ...]] = (0.5, 1.0, 2.0, 5.0, 10.0, 30.0, 60.0)

#: A label set is an ordered tuple of ``(name, value)`` pairs.
LabelPairs = tuple[tuple[str, str], ...]


def _escape(value: str) -> str:
    """Escape a label value per the Prometheus exposition rules."""
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _format_number(value: float) -> str:
    """Render a float without a trailing ``.0`` for integers."""
    if value == int(value):
        return str(int(value))
    return repr(value)


def _labels_key(labelnames: tuple[str, ...], labels: dict[str, str]) -> LabelPairs:
    """Normalize a ``**labels`` mapping into a stable, hashable key."""
    return tuple((name, str(labels.get(name, ""))) for name in labelnames)


def _render_labels(pairs: LabelPairs) -> str:
    """Render ``{a="b",c="d"}`` (empty string when there are no labels)."""
    if not pairs:
        return ""
    inner = ",".join(f'{name}="{_escape(value)}"' for name, value in pairs)
    return "{" + inner + "}"


def _render_bucket_labels(pairs: LabelPairs, bound: float) -> str:
    """Render a bucket label set with the ``le`` bound appended."""
    le = "+Inf" if bound == float("inf") else _format_number(bound)
    return _render_labels((*pairs, ("le", le)))


class Counter:
    """A monotonically increasing counter, optionally keyed by labels."""

    def __init__(
        self,
        name: str,
        labelnames: tuple[str, ...] = (),
        help_text: str = "",
    ) -> None:
        self.name = name
        self.labelnames = labelnames
        self.help = help_text or name
        self._values: dict[LabelPairs, float] = {}

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        """Increase the series identified by ``labels`` by ``amount``."""
        key = _labels_key(self.labelnames, labels)
        self._values[key] = self._values.get(key, 0.0) + amount

    def value(self, **labels: str) -> float:
        """Return the current value of the series identified by ``labels``."""
        return self._values.get(_labels_key(self.labelnames, labels), 0.0)

    def render(self) -> list[str]:
        """Render the counter family as Prometheus text lines."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} counter"]
        for key in sorted(self._values):
            lines.append(f"{self.name}{_render_labels(key)} {_format_number(self._values[key])}")
        return lines


class Gauge:
    """A gauge that can be set, incremented or decremented."""

    def __init__(
        self,
        name: str,
        labelnames: tuple[str, ...] = (),
        help_text: str = "",
    ) -> None:
        self.name = name
        self.labelnames = labelnames
        self.help = help_text or name
        self._values: dict[LabelPairs, float] = {}

    def set(self, value: float, **labels: str) -> None:  # noqa: A003 - Prometheus API
        """Set the series identified by ``labels`` to ``value``."""
        self._values[_labels_key(self.labelnames, labels)] = value

    def inc(self, amount: float = 1.0, **labels: str) -> None:
        """Increase the series identified by ``labels`` by ``amount``."""
        key = _labels_key(self.labelnames, labels)
        self._values[key] = self._values.get(key, 0.0) + amount

    def dec(self, amount: float = 1.0, **labels: str) -> None:
        """Decrease the series identified by ``labels`` by ``amount``."""
        key = _labels_key(self.labelnames, labels)
        self._values[key] = self._values.get(key, 0.0) - amount

    def value(self, **labels: str) -> float:
        """Return the current value of the series identified by ``labels``."""
        return self._values.get(_labels_key(self.labelnames, labels), 0.0)

    def render(self) -> list[str]:
        """Render the gauge family as Prometheus text lines."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} gauge"]
        if not self._values:
            lines.append(f"{self.name} 0")
            return lines
        for key in sorted(self._values):
            lines.append(f"{self.name}{_render_labels(key)} {_format_number(self._values[key])}")
        return lines


class Histogram:
    """A cumulative histogram with fixed buckets and optional labels."""

    def __init__(
        self,
        name: str,
        buckets: tuple[float, ...] = DEFAULT_LATENCY_BUCKETS,
        labelnames: tuple[str, ...] = (),
        help_text: str = "",
    ) -> None:
        self.name = name
        self.buckets = tuple(sorted(float(bound) for bound in buckets))
        self.labelnames = labelnames
        self.help = help_text or name
        # Per label-set: non-cumulative counts per bucket, running sum and count.
        self._bucket_counts: dict[LabelPairs, list[int]] = {}
        self._sums: dict[LabelPairs, float] = {}
        self._counts: dict[LabelPairs, int] = {}

    def observe(self, value: float, **labels: str) -> None:
        """Record one observation into the matching bucket and totals."""
        key = _labels_key(self.labelnames, labels)
        counts = self._bucket_counts.setdefault(key, [0] * len(self.buckets))
        for index, bound in enumerate(self.buckets):
            if value <= bound:
                counts[index] += 1
                break
        self._sums[key] = self._sums.get(key, 0.0) + value
        self._counts[key] = self._counts.get(key, 0) + 1

    def render(self) -> list[str]:
        """Render the histogram family as Prometheus text lines."""
        lines = [f"# HELP {self.name} {self.help}", f"# TYPE {self.name} histogram"]
        if not self._bucket_counts:
            if self.labelnames:
                return lines
            return lines + self._render_series((), [0] * len(self.buckets), 0.0, 0)
        for key in sorted(self._bucket_counts):
            lines.extend(
                self._render_series(
                    key,
                    self._bucket_counts[key],
                    self._sums.get(key, 0.0),
                    self._counts.get(key, 0),
                )
            )
        return lines

    def _render_series(
        self,
        key: LabelPairs,
        bucket_counts: list[int],
        total_sum: float,
        count: int,
    ) -> list[str]:
        lines: list[str] = []
        cumulative = 0
        for bound, bucket_count in zip(self.buckets, bucket_counts, strict=True):
            cumulative += bucket_count
            lines.append(
                f"{self.name}_bucket{_render_bucket_labels(key, bound)} {cumulative}"
            )
        lines.append(f"{self.name}_bucket{_render_bucket_labels(key, float('inf'))} {cumulative}")
        lines.append(f"{self.name}_sum{_render_labels(key)} {_format_number(total_sum)}")
        lines.append(f"{self.name}_count{_render_labels(key)} {count}")
        return lines


class MetricsRegistry:
    """Owns every metric named in design §7 and renders the ``/metrics`` text."""

    def __init__(self) -> None:
        self.http_requests_total = Counter(
            "http_requests_total",
            ("method", "path", "status"),
            "Total HTTP requests by method, path and status.",
        )
        self.http_request_duration_seconds = Histogram(
            "http_request_duration_seconds",
            DEFAULT_HTTP_DURATION_BUCKETS,
            ("method", "path"),
            "HTTP request latency in seconds.",
        )
        self.sse_connections_active = Gauge(
            "sse_connections_active",
            (),
            "Active SSE connections.",
        )
        self.sse_connections_total = Counter(
            "sse_connections_total",
            (),
            "Total SSE connections opened.",
        )
        self.sse_reconnects_total = Counter(
            "sse_reconnects_total",
            (),
            "Total SSE reconnections (Last-Event-ID present).",
        )
        self.prompt_total = Counter(
            "prompt_total",
            ("outcome",),
            "Prompts by terminal outcome.",
        )
        self.prompt_duration_seconds = Histogram(
            "prompt_duration_seconds",
            DEFAULT_LATENCY_BUCKETS,
            (),
            "Prompt turn latency in seconds.",
        )
        self.active_turns = Gauge(
            "active_turns",
            (),
            "Process-wide active turns across all frontends.",
        )
        self.turn_rejections_total = Counter(
            "turn_rejections_total",
            ("reason",),
            "Turn submissions rejected by the concurrency guard, by reason.",
        )
        self.concurrency_limit = Gauge(
            "concurrency_limit",
            (),
            "Effective maximum concurrent turns (distinct sessions).",
        )
        self.reconcile_total = Counter(
            "reconcile_total",
            ("result",),
            "Reconcile outcomes.",
        )
        self.permission_requests_total = Counter(
            "permission_requests_total",
            (),
            "Permission requests shown to a client.",
        )
        self.permission_latency_seconds = Histogram(
            "permission_latency_seconds",
            DEFAULT_LATENCY_BUCKETS,
            (),
            "Permission resolution latency in seconds.",
        )
        self.errors_total = Counter(
            "errors_total",
            ("type",),
            "Errors by failure kind.",
        )
        self._families: tuple[Counter | Gauge | Histogram, ...] = (
            self.http_requests_total,
            self.http_request_duration_seconds,
            self.sse_connections_active,
            self.sse_connections_total,
            self.sse_reconnects_total,
            self.prompt_total,
            self.prompt_duration_seconds,
            self.active_turns,
            self.turn_rejections_total,
            self.concurrency_limit,
            self.reconcile_total,
            self.permission_requests_total,
            self.permission_latency_seconds,
            self.errors_total,
        )

    def record_http(
        self,
        method: str,
        path: str,
        status: int,
        duration_seconds: float,
    ) -> None:
        """Record one HTTP request in the counter and duration histogram."""
        self.http_requests_total.inc(method=method, path=path, status=str(status))
        self.http_request_duration_seconds.observe(duration_seconds, method=method, path=path)

    def record_error(self, error_type: str) -> None:
        """Increment ``errors_total`` for one failure kind."""
        self.errors_total.inc(type=error_type)

    def record_prompt_outcome(
        self,
        outcome: str,
        *,
        duration_seconds: float | None = None,
    ) -> None:
        """Count a prompt outcome and, when known, observe its duration."""
        self.prompt_total.inc(outcome=outcome)
        if duration_seconds is not None:
            self.prompt_duration_seconds.observe(duration_seconds)

    def record_reconcile(self, result: str) -> None:
        """Count one reconcile outcome (``idle``/``aborted``/``busy``)."""
        self.reconcile_total.inc(result=result)

    def record_turn_rejection(self, reason: str) -> None:
        """Count one guard rejection by ``reason`` (R-OBS-01)."""
        self.turn_rejections_total.inc(reason=reason)

    def set_active_turns(self, value: float) -> None:
        """Set the ``active_turns`` gauge to an absolute value."""
        self.active_turns.set(value)

    def set_concurrency_limit(self, limit: int) -> None:
        """Set the ``concurrency_limit`` gauge to the effective limit."""
        self.concurrency_limit.set(limit)

    def render(self) -> str:
        """Render every metric family as one Prometheus text document."""
        lines: list[str] = []
        for family in self._families:
            lines.extend(family.render())
        return "\n".join(lines) + "\n"
