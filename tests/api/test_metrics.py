"""MetricsRegistry tests (task 8.4 / R-OBS-04 / ADR-3).

The hand-rolled registry must expose every metric named in design §7 and render
valid Prometheus text (counters, gauges and cumulative histograms with +Inf).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from api.chat_view import ApiChatView
from api.metrics import MetricsRegistry
from api.sse import ConversationEventSink
from services.conversation import ConversationKey
from tests.api.support import auth, build_client, fake_core

_EXPECTED_NAMES = (
    "http_requests_total",
    "http_request_duration_seconds",
    "sse_connections_active",
    "sse_connections_total",
    "sse_reconnects_total",
    "prompt_total",
    "prompt_duration_seconds",
    "active_turns",
    "turn_rejections_total",
    "concurrency_limit",
    "reconcile_total",
    "permission_requests_total",
    "permission_latency_seconds",
    "errors_total",
)


def test_render_contains_every_metric_name() -> None:
    text = MetricsRegistry().render()
    for name in _EXPECTED_NAMES:
        assert name in text, f"missing metric {name}"


def test_counters_and_gauge_render_expected_samples() -> None:
    registry = MetricsRegistry()
    registry.record_http("GET", "/v1/status", 200, 0.02)
    registry.sse_connections_active.set(1)
    registry.sse_connections_total.inc()
    registry.sse_reconnects_total.inc()
    registry.prompt_total.inc(outcome="completed")
    registry.record_reconcile("idle")
    registry.permission_requests_total.inc()
    registry.record_error("auth")

    text = registry.render()
    assert 'http_requests_total{method="GET",path="/v1/status",status="200"} 1' in text
    assert "sse_connections_active 1" in text
    assert "sse_connections_total 1" in text
    assert "sse_reconnects_total 1" in text
    assert 'prompt_total{outcome="completed"} 1' in text
    assert 'reconcile_total{result="idle"} 1' in text
    assert "permission_requests_total 1" in text
    assert 'errors_total{type="auth"} 1' in text


def test_concurrency_metrics_render() -> None:
    """R-OBS-01: active turns gauge, rejections by reason and the limit."""
    registry = MetricsRegistry()
    registry.active_turns.inc()
    registry.active_turns.inc()
    registry.record_turn_rejection("concurrency_limit")
    registry.record_turn_rejection("session_busy")
    registry.set_concurrency_limit(3)

    text = registry.render()
    assert "active_turns 2" in text
    assert 'turn_rejections_total{reason="concurrency_limit"} 1' in text
    assert 'turn_rejections_total{reason="session_busy"} 1' in text
    assert "concurrency_limit 3" in text


def test_histograms_render_cumulative_buckets() -> None:
    registry = MetricsRegistry()
    registry.record_http("GET", "/v1/status", 200, 0.02)
    registry.permission_latency_seconds.observe(1.5)

    text = registry.render()
    # HTTP request latency bucket lines carry the method/path labels.
    assert "http_request_duration_seconds_bucket" in text
    assert 'le="0.05"' in text
    assert 'le="+Inf"' in text
    # The 0.02s observation lands in the <=0.05 bucket.
    assert (
        'http_request_duration_seconds_bucket{method="GET",path="/v1/status",le="0.01"} 0'
        in text
    )
    assert (
        'http_request_duration_seconds_bucket{method="GET",path="/v1/status",le="0.05"} 1'
        in text
    )
    assert "permission_latency_seconds_count 1" in text
    assert "permission_latency_seconds_sum 1.5" in text
    assert 'permission_latency_seconds_bucket{le="+Inf"} 1' in text


async def test_api_chat_view_no_longer_owns_the_active_turns_gauge() -> None:
    """The gauge is pulled at scrape time; the view must not inc/dec it."""
    registry = MetricsRegistry()
    sink = ConversationEventSink("api:abc")
    view = ApiChatView(
        ConversationKey("api:abc"),
        "turn-1",
        sink,
        session_name="chat-1",
        metrics=registry,
    )

    handle = await view.start_progress()
    assert registry.active_turns.value() == 0

    await handle.finish("done")
    assert registry.active_turns.value() == 0


class _CountingPromptService:
    """A core prompt service with one held (non-API) turn in flight."""

    max_concurrent_turns = 3

    def total_active_turns(self) -> int:
        return 1


def test_active_turns_is_pulled_from_the_core_at_scrape_time(tmp_path: Path) -> None:
    """A core turn shows as ``active_turns=1`` with zero API-originated turns."""
    core: Any = fake_core(prompt_service=_CountingPromptService())
    client, _store, token, _cid = build_client(core, tmp_path)
    with client:
        response = client.get("/metrics", headers=auth(token))
    assert response.status_code == 200
    assert "active_turns 1" in response.text

