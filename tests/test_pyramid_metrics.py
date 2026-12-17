"""Static consistency guard for the behavioral test pyramid (task 1.6).

The guard is classified ``static`` (source/AST + in-process collection data;
no subprocess) and accounts for itself: its five tests are part of the
calibrated ``SNAPSHOT_COUNTS`` and of the collected marker counts.

Contract exception: the fast subset rule "no test >1s" applies to behavioral
tests (``unit``/``component``/``integration``). This static pyramid guard is
exempt (target <=2s) because it must scan the whole suite/AST to prove the
classification invariants.
"""

from __future__ import annotations

import ast
import warnings
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from tests.pyramid_classification import SNAPSHOT_COUNTS, category_for_nodeid
from tests.pyramid_metrics_core import (
    CATEGORY_MARKERS,
    ORTHOGONAL_MARKERS,
    PYRAMID_COUNTS_KEY,
    evaluate_metrics,
)

pytestmark = pytest.mark.static

_ROOT = Path(__file__).resolve().parent.parent
_TESTS_DIR = Path(__file__).resolve().parent

_HELPER_NAMES = frozenset(
    {"run_python", "probe_import", "probe_import_batch", "run_script_batch"}
)
_SUBPROCESS_METHODS = frozenset({"run", "Popen", "call", "check_call", "check_output"})
_ASYNC_SUBPROCESS_FUNCS = frozenset(
    {"create_subprocess_exec", "create_subprocess_shell"}
)


@dataclass(frozen=True)
class _TestEntry:
    nodeid: str
    explicit_categories: tuple[str, ...]
    effective_category: str | None
    signal: str | None


def _category_names(item: Any) -> list[str]:
    return [mark.name for mark in item.iter_markers() if mark.name in CATEGORY_MARKERS]


def _import_aliases(tree: ast.Module) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in {"subprocess", "asyncio"}:
                    aliases[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            for alias in node.names:
                if module.endswith("seam_support") and alias.name in _HELPER_NAMES:
                    aliases[alias.asname or alias.name] = alias.name
    return aliases


def _direct_signal(node: ast.AST, aliases: dict[str, str]) -> str | None:
    for child in ast.walk(node):
        if not isinstance(child, ast.Call):
            continue
        func = child.func
        if isinstance(func, ast.Name):
            canonical = aliases.get(func.id, func.id)
            if canonical in _HELPER_NAMES:
                return canonical
        elif isinstance(func, ast.Attribute):
            attr = func.attr
            if attr in _HELPER_NAMES:
                return attr
            if attr in _ASYNC_SUBPROCESS_FUNCS:
                return f"asyncio.{attr}"
            if attr in _SUBPROCESS_METHODS:
                value = func.value
                if isinstance(value, ast.Name) and aliases.get(value.id, value.id) == "subprocess":
                    return f"subprocess.{attr}"
                if isinstance(value, ast.Attribute) and value.attr == "subprocess":
                    return f"asyncio.subprocess.{attr}"
    return None


def _called_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for child in ast.walk(node):
        if isinstance(child, ast.Call) and isinstance(child.func, ast.Name):
            names.add(child.func.id)
    return names


def _marker_categories(node: ast.AST) -> list[str]:
    if isinstance(node, ast.Call):
        return _marker_categories(node.func)
    if isinstance(node, ast.Attribute):
        if node.attr in CATEGORY_MARKERS:
            parent = node.value
            if isinstance(parent, ast.Attribute) and parent.attr == "mark":
                return [node.attr]
        return []
    if isinstance(node, (ast.List, ast.Tuple)):
        categories: list[str] = []
        for element in node.elts:
            categories.extend(_marker_categories(element))
        return categories
    return []


def _decorator_categories(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> list[str]:
    categories: list[str] = []
    for decorator in node.decorator_list:
        categories.extend(_marker_categories(decorator))
    return categories


def _module_categories(tree: ast.Module) -> list[str]:
    categories: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign):
            is_pytestmark = any(
                isinstance(target, ast.Name) and target.id == "pytestmark"
                for target in node.targets
            )
            if is_pytestmark:
                categories.extend(_marker_categories(node.value))
        elif isinstance(node, ast.AnnAssign):
            target = node.target
            if (
                isinstance(target, ast.Name)
                and target.id == "pytestmark"
                and node.value is not None
            ):
                categories.extend(_marker_categories(node.value))
    return categories


_ANALYSIS_CACHE: dict[Path, list[_TestEntry]] = {}


def _analyze_test_file(path: Path) -> list[_TestEntry]:
    cached = _ANALYSIS_CACHE.get(path)
    if cached is not None:
        return cached
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    aliases = _import_aliases(tree)
    helpers = {
        node.name: node
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    memo: dict[str, str | None] = {}

    def helper_signal(name: str, stack: tuple[str, ...]) -> str | None:
        if name in memo:
            return memo[name]
        if name in stack or name not in helpers:
            return None
        helper = helpers[name]
        signal = _direct_signal(helper, aliases)
        if signal is None:
            for called in _called_names(helper):
                if called in helpers and called != name:
                    signal = helper_signal(called, (*stack, name))
                    if signal is not None:
                        break
        memo[name] = signal
        return signal

    def function_signal(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str | None:
        signal = _direct_signal(node, aliases)
        if signal is not None:
            return signal
        for called in _called_names(node):
            if called in helpers:
                helper_signal_value = helper_signal(called, ())
                if helper_signal_value is not None:
                    return helper_signal_value
        return None

    module_categories = _module_categories(tree)
    relative = path.relative_to(_ROOT).as_posix()
    entries: list[_TestEntry] = []

    def add_entry(
        class_name: str | None,
        function: ast.FunctionDef | ast.AsyncFunctionDef,
        inherited: list[str],
    ) -> None:
        base = (
            f"{relative}::{class_name}::{function.name}"
            if class_name
            else f"{relative}::{function.name}"
        )
        explicit = (
            list(module_categories)
            + list(inherited)
            + _decorator_categories(function)
        )
        effective: str | None
        if len(explicit) == 1:
            effective = explicit[0]
        elif len(explicit) == 0:
            effective = category_for_nodeid(base)
        else:
            effective = None
        entries.append(
            _TestEntry(
                nodeid=base,
                explicit_categories=tuple(explicit),
                effective_category=effective,
                signal=function_signal(function),
            )
        )

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name.startswith("test"):
                add_entry(None, node, [])
        elif isinstance(node, ast.ClassDef):
            class_categories = _decorator_categories(node)
            for member in node.body:
                if isinstance(
                    member, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and member.name.startswith("test"):
                    add_entry(node.name, member, class_categories)
    _ANALYSIS_CACHE[path] = entries
    return entries


def _all_test_entries() -> list[_TestEntry]:
    paths: set[Path] = set()
    for pattern in ("test_*.py", "*_test.py"):
        paths.update(_TESTS_DIR.rglob(pattern))
    entries: list[_TestEntry] = []
    for path in sorted(paths):
        entries.extend(_analyze_test_file(path))
    return entries


def _item_key(item: Any) -> tuple[str | None, str]:
    cls_name = item.cls.__name__ if getattr(item, "cls", None) is not None else None
    name = getattr(item, "originalname", None) or item.name.split("[", 1)[0]
    return (cls_name, str(name))


def _category_problems(
    static_entries: list[_TestEntry],
    items: list[Any],
) -> list[str]:
    problems: list[str] = []
    for entry in static_entries:
        if len(entry.explicit_categories) > 1:
            problems.append(
                f"{entry.nodeid}: multiple explicit category markers "
                f"{list(entry.explicit_categories)}"
            )
        elif entry.effective_category is None:
            problems.append(f"{entry.nodeid}: no effective category")
    for item in items:
        categories = _category_names(item)
        if len(categories) != 1:
            problems.append(
                f"{item.nodeid}: expected exactly 1 category marker, got {categories}"
            )
    return problems


def _fresh_interpreter_problems(entries: list[_TestEntry]) -> list[str]:
    problems: list[str] = []
    for entry in entries:
        if entry.signal is None:
            continue
        if entry.effective_category not in {"architecture", "e2e"}:
            problems.append(
                f"{entry.nodeid}: uses fresh-interpreter signal '{entry.signal}' "
                f"but has category '{entry.effective_category}'; "
                "must be 'architecture' or 'e2e'"
            )
    return problems


def test_exactly_one_category_marker_per_collected_test(
    request: pytest.FixtureRequest,
) -> None:
    assert "slow" not in CATEGORY_MARKERS
    assert "slow" in ORTHOGONAL_MARKERS
    static_entries = _all_test_entries()
    assert static_entries, "static test discovery found no test functions"
    problems = _category_problems(
        static_entries,
        list(request.session.items),
    )
    assert not problems, "Category marker invariant violated:\n" + "\n".join(problems)


def test_fresh_interpreter_usage_requires_architecture_or_e2e(
    request: pytest.FixtureRequest,
) -> None:
    direct_samples = {
        "subprocess.run(['echo'])": "subprocess.run",
        "run_python('import sys')": "run_python",
        "probe_import('core_config')": "probe_import",
    }
    for source, expected in direct_samples.items():
        assert _direct_signal(ast.parse(source), {}) == expected

    static_entries = _all_test_entries()
    checked = sum(1 for entry in static_entries if entry.signal is not None)
    problems = _fresh_interpreter_problems(static_entries)
    for item in request.session.items:
        path = Path(str(item.path))
        cls_name, func_name = _item_key(item)
        relative = path.relative_to(_ROOT).as_posix()
        base = f"{relative}::{cls_name}::{func_name}" if cls_name else f"{relative}::{func_name}"
        for entry in _analyze_test_file(path):
            if entry.nodeid != base:
                continue
            if entry.signal is not None:
                categories = _category_names(item)
                if not any(category in {"architecture", "e2e"} for category in categories):
                    problems.append(
                        f"{item.nodeid}: collected category {categories} contradicts "
                        f"fresh-interpreter signal '{entry.signal}'"
                    )
            break
    assert checked > 0, "structural fresh-interpreter scan matched no tests"
    assert not problems, "Fresh-interpreter consistency rule violated:\n" + "\n".join(
        problems
    )


def test_category_rule_flags_double_marker_negative_injection() -> None:
    tree = ast.parse(
        "import pytest\n"
        "pytestmark = [pytest.mark.unit, pytest.mark.component]\n"
    )
    detected = _module_categories(tree)
    assert detected == ["unit", "component"]
    entry = _TestEntry(
        nodeid="tests/test_injected.py::test_double_marker",
        explicit_categories=tuple(detected),
        effective_category=None,
        signal=None,
    )
    problems = _category_problems([entry], [])
    assert len(problems) == 1
    assert "tests/test_injected.py::test_double_marker" in problems[0]
    assert "multiple explicit category markers" in problems[0]
    assert "['unit', 'component']" in problems[0]


def test_fresh_interpreter_rule_flags_unit_subprocess_negative_injection() -> None:
    source = (
        "import subprocess\n"
        "def test_bad():\n"
        "    subprocess.run(['echo'])\n"
    )
    signal = _direct_signal(ast.parse(source), {})
    assert signal == "subprocess.run"
    entry = _TestEntry(
        nodeid="tests/test_injected.py::test_bad",
        explicit_categories=("unit",),
        effective_category="unit",
        signal=signal,
    )
    problems = _fresh_interpreter_problems([entry])
    assert len(problems) == 1
    assert "tests/test_injected.py::test_bad" in problems[0]
    assert "fresh-interpreter signal 'subprocess.run'" in problems[0]
    assert "has category 'unit'" in problems[0]
    assert "must be 'architecture' or 'e2e'" in problems[0]


def test_band_checks_and_hard_gate(request: pytest.FixtureRequest) -> None:
    own_categories = _category_names(request.node)
    assert own_categories == ["static"], (
        f"guard must be classified static, got {own_categories}"
    )

    snapshot = {name: int(SNAPSHOT_COUNTS.get(name, 0)) for name in CATEGORY_MARKERS}
    collected = request.config.stash.get(PYRAMID_COUNTS_KEY, None)
    collected_paths = {Path(str(item.path)).resolve() for item in request.session.items}
    if collected is not None and len(collected_paths) > 1 and sum(collected.values()) >= 100:
        counts = {name: int(collected.get(name, 0)) for name in CATEGORY_MARKERS}
        assert counts == snapshot, (
            "Tracked SNAPSHOT_COUNTS is stale; update tests/pyramid_classification.py "
            f"from the audit inventory (collected={counts}, snapshot={snapshot})"
        )
    else:
        counts = snapshot

    evaluation = evaluate_metrics(counts)
    totals = evaluation.totals
    assert totals.B > 0 and totals.T > 0

    for rule in evaluation.rules:
        ratio_text = f"{rule.numerator}/{rule.denominator} = {rule.ratio:.2%}"
        if rule.status == "WARN":
            warnings.warn(
                f"Pyramid guide band warning: {rule.name} {ratio_text} ({rule.detail})",
                stacklevel=1,
            )
            continue
        if not (rule.blocking and rule.status == "FAIL"):
            continue
        pytest.fail(f"Hard pyramid gate failed: {rule.name} {ratio_text} ({rule.detail})")
