#!/usr/bin/env python3
"""Test-pyramid metrics: marker counts, band checks and runtime budgets."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.pyramid_metrics_core import (  # noqa: E402
    BEHAVIORAL_CATEGORIES,
    CATEGORY_MARKERS,
    FULL_BUDGET_SECONDS,
    SLOW_TESTS_GLOBAL_MAX,
    MetricsEvaluation,
    PyramidTotals,
    compute_totals,
    evaluate_metrics,
)

_DURATION_LINE_RE = re.compile(r"^\s*([0-9]+\.[0-9]+)s\s+(call|setup|teardown)\s+(.+?)\s*$")
_SUMMARY_TIME_RE = re.compile(r"=+.*?\bin\s+([0-9]+\.[0-9]+)s\b")


class _Collector:
    def __init__(self) -> None:
        self.items: list[Any] = []

    def pytest_collection_finish(self, session: Any) -> None:
        self.items = list(session.items)


def collect_counts() -> dict[str, int]:
    collector = _Collector()
    args = ["tests/", "--collect-only", "-q", "--strict-markers", "-o", "addopts="]
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer), contextlib.redirect_stderr(buffer):
        code = pytest.main(args, plugins=[collector])
    if code != 0:
        raise SystemExit(f"pytest collection failed (code {code}):\n{buffer.getvalue()}")
    counts: Counter[str] = Counter()
    for item in collector.items:
        categories = [
            mark.name
            for mark in item.iter_markers()
            if mark.name in CATEGORY_MARKERS
        ]
        if len(categories) != 1:
            raise SystemExit(
                f"{item.nodeid} has {len(categories)} category markers: {categories}"
            )
        counts[categories[0]] += 1
    return {name: counts.get(name, 0) for name in CATEGORY_MARKERS}


def _read_duration_file(path: Path) -> str:
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("utf-16", errors="replace")


def parse_duration_output(text: str) -> dict[str, Any]:
    per_test: dict[str, float] = {}
    phases: list[dict[str, Any]] = []
    elapsed: float | None = None
    for line in text.splitlines():
        match = _DURATION_LINE_RE.match(line)
        if match:
            seconds = float(match.group(1))
            phase = match.group(2)
            nodeid = match.group(3).strip()
            phases.append({"seconds": seconds, "phase": phase, "nodeid": nodeid})
            previous = per_test.get(nodeid, 0.0)
            if seconds > previous:
                per_test[nodeid] = seconds
            continue
        summary = _SUMMARY_TIME_RE.search(line)
        if summary:
            elapsed = float(summary.group(1))
    slow = sorted(
        ((seconds, nodeid) for nodeid, seconds in per_test.items() if seconds > 1.0),
        reverse=True,
    )
    return {
        "elapsed_seconds": elapsed,
        "slow_tests": [
            {"seconds": round(seconds, 2), "nodeid": nodeid} for seconds, nodeid in slow
        ],
        "top_phases": phases,
    }


def run_durations(durations: int) -> dict[str, Any]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        "tests/",
        "-q",
        "--durations",
        str(durations),
        "-o",
        "addopts=--strict-markers",
    ]
    process = subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    parsed = parse_duration_output(process.stdout + "\n" + process.stderr)
    parsed["returncode"] = process.returncode
    return parsed


def _print_counts(
    counts: dict[str, int],
    totals: PyramidTotals,
    evaluation: MetricsEvaluation,
) -> None:
    print("=== Metricas de la piramide de tests ===")
    print(f"{'Categoria':<14}{'Conteo':>8}{'% de B':>10}{'% de T':>10}")
    for name in CATEGORY_MARKERS:
        count = counts.get(name, 0)
        pct_b = (count / totals.B * 100.0) if totals.B and name in BEHAVIORAL_CATEGORIES else None
        pct_t = (count / totals.T * 100.0) if totals.T else 0.0
        b_cell = f"{pct_b:8.1f}%" if pct_b is not None else "       -"
        print(f"{name:<14}{count:>8}{b_cell:>10}{pct_t:>9.1f}%")
    print()
    print(
        f"Denominadores: B={totals.B} (unit+component+integration), "
        f"G={totals.G} (architecture+static), E={totals.E} (e2e), T={totals.T} (total)"
    )
    print()
    print(f"{'Regla':<22}{'N/D':>14}{'Ratio':>9}{'Estado':>9}{'Bloquea':>9}  Detalle")
    for rule in evaluation.rules:
        blocking = "si" if rule.blocking and rule.status == "FAIL" else "no"
        nd = f"{rule.numerator}/{rule.denominator}"
        print(
            f"{rule.name:<22}{nd:>14}{rule.ratio * 100:8.2f}%"
            f"{rule.status:>9}{blocking:>9}  {rule.detail}"
        )


def _print_durations(durations: dict[str, Any], requested: int) -> None:
    print()
    print(f"=== Duraciones (top {requested} fases) ===")
    elapsed = durations.get("elapsed_seconds")
    print(f"Full suite elapsed: {elapsed if elapsed is not None else 'n/d'}s "
          f"(presupuesto <= {FULL_BUDGET_SECONDS:.0f}s)")
    slow_tests = durations.get("slow_tests", [])
    slow_status = "PASS" if len(slow_tests) < SLOW_TESTS_GLOBAL_MAX else "WARN"
    print(
        f"Tests >1s: {len(slow_tests)} (objetivo < {SLOW_TESTS_GLOBAL_MAX}) -> {slow_status}"
    )
    for entry in sorted(
        durations.get("top_phases", []), key=lambda item: item["seconds"], reverse=True
    )[:requested]:
        print(f"  {entry['seconds']:>7.2f}s {entry['phase']:<8} {entry['nodeid']}")


def _to_json(
    counts: dict[str, int],
    totals: PyramidTotals,
    evaluation: MetricsEvaluation,
    durations: dict[str, Any] | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "counts": counts,
        "totals": {"B": totals.B, "G": totals.G, "E": totals.E, "T": totals.T},
        "rules": [
            {
                "name": rule.name,
                "numerator": rule.numerator,
                "denominator": rule.denominator,
                "ratio": rule.ratio,
                "status": rule.status,
                "blocking": rule.blocking,
                "detail": rule.detail,
            }
            for rule in evaluation.rules
        ],
        "blocking_failures": [rule.name for rule in evaluation.blocking_failures],
    }
    if durations is not None:
        payload["durations"] = durations
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Test pyramid metrics and band checks")
    parser.add_argument(
        "--check",
        action="store_true",
        help="Exit non-zero when a blocking band rule is violated",
    )
    parser.add_argument("--json", action="store_true", help="Machine-readable JSON output")
    parser.add_argument(
        "--collect-only",
        action="store_true",
        help="Only collect marker counts (default mode; no test execution)",
    )
    parser.add_argument(
        "--durations",
        nargs="?",
        const=25,
        type=int,
        default=None,
        metavar="N",
        help="Run the suite with --durations=N and report runtime budgets",
    )
    parser.add_argument(
        "--durations-file",
        type=Path,
        default=None,
        help="Parse a saved pytest output file instead of running the suite",
    )
    args = parser.parse_args(argv)

    counts = collect_counts()
    totals = compute_totals(counts)
    evaluation = evaluate_metrics(counts)

    durations: dict[str, Any] | None = None
    if args.durations_file is not None:
        durations = parse_duration_output(_read_duration_file(args.durations_file))
        durations["requested"] = args.durations if args.durations is not None else 25
    elif args.durations is not None:
        durations = run_durations(args.durations)
        durations["requested"] = args.durations

    if args.json:
        print(json.dumps(_to_json(counts, totals, evaluation, durations), indent=2))
    else:
        _print_counts(counts, totals, evaluation)
        if durations is not None:
            _print_durations(durations, int(durations.get("requested", 25)))

    if args.check and evaluation.blocking_failures:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
