"""Shared thresholds and band evaluation for the behavioral test pyramid.

Denominators (Amendment 2):
- B = unit + component + integration (behavioral tests)
- G = architecture + static (guardrails)
- E = e2e
- T = B + G + E (all collected tests)

Only the hard gate (unit + component >= 75% of B), guardrails G/T > 8% and
E/T > 2% block. Individual behavioral bands are guidance warnings.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import pytest

PYRAMID_COUNTS_KEY: pytest.StashKey[dict[str, int]] = pytest.StashKey()

CATEGORY_MARKERS = (
    "unit",
    "component",
    "integration",
    "architecture",
    "static",
    "e2e",
)
ORTHOGONAL_MARKERS = ("slow",)
BEHAVIORAL_CATEGORIES = ("unit", "component", "integration")
GUARDRAIL_CATEGORIES = ("architecture", "static")

UNIT_BAND = (0.50, 0.65)
COMPONENT_BAND = (0.15, 0.25)
INTEGRATION_BAND = (0.15, 0.25)
UNIT_COMPONENT_MIN = 0.75
GUARDRAIL_TARGET_MAX = 0.05
GUARDRAIL_WARN_MAX = 0.08
E2E_TARGET_MAX = 0.02

# Pre-dedupe known gap (Phase 1b): 156 guardrails / 1895 = 8.23% (without the
# guard tests); with the three static guard tests 159 / 1898 = 8.38%. Task 3.8
# (dedupe/merge of duplicated probes) must bring G/T back to <= 8% (target 5%).
KNOWN_GAP_GUARDRAILS_DEDUPE_TASK = "3.8"
KNOWN_GAP_GUARDRAILS_CEILING = 0.085

# Runtime budgets (validated after Phase 1b re-leveling; reported by metrics).
FAST_BUDGET_SECONDS = 90.0
INTEGRATION_BUDGET_SECONDS = 120.0
ARCHITECTURE_BUDGET_SECONDS = 60.0
FULL_BUDGET_SECONDS = 270.0
SLOW_TESTS_GLOBAL_MAX = 10


@dataclass(frozen=True)
class RuleResult:
    name: str
    numerator: int
    denominator: int
    ratio: float
    status: str
    blocking: bool
    detail: str


@dataclass(frozen=True)
class PyramidTotals:
    B: int
    G: int
    E: int
    T: int


@dataclass(frozen=True)
class MetricsEvaluation:
    totals: PyramidTotals
    rules: tuple[RuleResult, ...]

    @property
    def blocking_failures(self) -> tuple[RuleResult, ...]:
        return tuple(r for r in self.rules if r.blocking and r.status == "FAIL")


def _ratio(numerator: int, denominator: int) -> float:
    return numerator / denominator if denominator else 0.0


def compute_totals(counts: Mapping[str, int]) -> PyramidTotals:
    by_category = {name: counts.get(name, 0) for name in CATEGORY_MARKERS}
    behavioral = sum(by_category[name] for name in BEHAVIORAL_CATEGORIES)
    guardrails = sum(by_category[name] for name in GUARDRAIL_CATEGORIES)
    e2e = by_category["e2e"]
    return PyramidTotals(
        B=behavioral,
        G=guardrails,
        E=e2e,
        T=behavioral + guardrails + e2e,
    )


def _guide_rule(
    name: str,
    numerator: int,
    denominator: int,
    band: tuple[float, float],
) -> RuleResult:
    ratio = _ratio(numerator, denominator)
    low, high = band
    in_band = low <= ratio <= high
    detail = f"guia {low:.0%}-{high:.0%} de B"
    return RuleResult(
        name=name,
        numerator=numerator,
        denominator=denominator,
        ratio=ratio,
        status="PASS" if in_band else "WARN",
        blocking=False,
        detail=detail,
    )


def evaluate_metrics(counts: Mapping[str, int]) -> MetricsEvaluation:
    by_category = {name: counts.get(name, 0) for name in CATEGORY_MARKERS}
    totals = compute_totals(by_category)
    unit = by_category["unit"]
    component = by_category["component"]
    integration = by_category["integration"]

    rules: list[RuleResult] = [
        _guide_rule("unit", unit, totals.B, UNIT_BAND),
        _guide_rule("component", component, totals.B, COMPONENT_BAND),
        _guide_rule("integration", integration, totals.B, INTEGRATION_BAND),
    ]

    gate_num = unit + component
    gate_ratio = _ratio(gate_num, totals.B)
    rules.append(
        RuleResult(
            name="unit+component gate",
            numerator=gate_num,
            denominator=totals.B,
            ratio=gate_ratio,
            status="PASS" if gate_ratio >= UNIT_COMPONENT_MIN else "FAIL",
            blocking=gate_ratio < UNIT_COMPONENT_MIN,
            detail=f"gate duro unit+component >= {UNIT_COMPONENT_MIN:.0%} de B",
        )
    )

    guardrail_ratio = _ratio(totals.G, totals.T)
    if guardrail_ratio <= GUARDRAIL_TARGET_MAX:
        guardrail_status = "PASS"
    elif guardrail_ratio <= GUARDRAIL_WARN_MAX:
        guardrail_status = "WARN"
    else:
        guardrail_status = "FAIL"
    guardrail_detail = (
        f"G/T objetivo <= {GUARDRAIL_TARGET_MAX:.0%}; "
        f"> {GUARDRAIL_WARN_MAX:.0%} bloqueante; "
        f"KNOWN_GAP pre-dedupe (tarea {KNOWN_GAP_GUARDRAILS_DEDUPE_TASK})"
    )
    rules.append(
        RuleResult(
            name="guardrails",
            numerator=totals.G,
            denominator=totals.T,
            ratio=guardrail_ratio,
            status=guardrail_status,
            blocking=guardrail_status == "FAIL",
            detail=guardrail_detail,
        )
    )

    e2e_ratio = _ratio(totals.E, totals.T)
    rules.append(
        RuleResult(
            name="e2e",
            numerator=totals.E,
            denominator=totals.T,
            ratio=e2e_ratio,
            status="PASS" if e2e_ratio <= E2E_TARGET_MAX else "FAIL",
            blocking=e2e_ratio > E2E_TARGET_MAX,
            detail=f"E/T objetivo <= {E2E_TARGET_MAX:.0%}; > {E2E_TARGET_MAX:.0%} bloqueante",
        )
    )

    return MetricsEvaluation(totals=totals, rules=tuple(rules))
