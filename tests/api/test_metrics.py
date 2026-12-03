"""MetricsRegistry tests (task 8.4 / R-OBS-04 / ADR-3).

The hand-rolled registry must expose every metric named in design §7 and render
valid Prometheus text (counters, gauges and cumulative histograms with +Inf).
"""

from __future__ import annotations

from api.metrics import MetricsRegistry

_EXPECTED_NAMES = (
    "http_requests_total",
    "http_request_duration_seconds",
    "sse_connections_active",
    "sse_connections_total",
    "sse_reconnects_total",
    "prompt_total",
    "prompt_duration_seconds",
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
