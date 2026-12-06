"""AST-based import scanner for the hexagonal boundary tests (R-LEAK-03).

Boundary checks must react to REAL imports, never to the words appearing in a
comment, a docstring or a string literal. Parsing the source with :mod:`ast`
gives exactly that: :func:`imported_modules` walks the statement tree and
returns the imported root packages.

Both ``import a.b`` and ``from a.b import c`` report the ROOT package ``a`` so
callers can express a rule like "``services/**`` must not import ``api``,
``fastapi`` or any frontend" as a simple set intersection. Relative imports
(``from . import x``) have no absolute package and are ignored.
"""

from __future__ import annotations

import ast
from pathlib import Path


def imported_modules(path: Path | str) -> set[str]:
    """Return the ROOT module names imported by the Python file at ``path``.

    For example, ``import a.b.c`` and ``from a.b import d`` both yield ``"a"``.
    Only true import statements count; text inside comments, strings or
    docstrings is ignored because the source is parsed as an AST.
    """
    source = Path(path).read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))

    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                modules.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            # level > 0 is a relative import; it has no absolute root package.
            modules.add(node.module.split(".")[0])
    return modules


def find_import_offenders(
    root: Path | str, forbidden: set[str], *, pattern: str = "*.py"
) -> list[str]:
    """Return ``path: [modules]`` lines for files importing a forbidden root.

    ``root`` is scanned recursively. Each offender is rendered as
    ``"{path}: {sorted(hits)}"`` so a failing test points straight at the file.
    """
    root_path = Path(root)
    offenders: list[str] = []
    for path in sorted(root_path.rglob(pattern)):
        hits = imported_modules(path) & forbidden
        if hits:
            offenders.append(f"{path}: {sorted(hits)}")
    return offenders
