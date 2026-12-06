"""Unit tests for the AST import scanner (T4.4 / R-LEAK-03).

The boundary tests depend on this helper reporting REAL imports only: words in
comments, strings or docstrings must never trigger a false positive.
"""

from __future__ import annotations

from pathlib import Path

from tests.import_scan import find_import_offenders, imported_modules


def _write(tmp_path: Path, source: str) -> Path:
    path = tmp_path / "sample.py"
    path.write_text(source, encoding="utf-8")
    return path


def test_reports_plain_and_from_imports(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "import os\n"
        "import a.b.c\n"
        "from pathlib import Path\n"
        "from json.decoder import JSONDecoder\n",
    )

    assert imported_modules(path) == {"os", "a", "pathlib", "json"}


def test_ignores_comments_strings_and_docstrings(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        '"""Module docstring mentioning `import evil` and `from evil import x`."""\n'
        "# import pwned\n"
        "value = 'from pwned import y'\n"
        "other = \"import pwned\"\n"
        "import os\n",
    )

    assert imported_modules(path) == {"os"}


def test_ignores_relative_imports(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "from . import sibling\n"
        "from .pkg import thing\n"
        "from ..other import thing2\n",
    )

    assert imported_modules(path) == set()


def test_find_import_offenders_flags_only_real_imports(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "clean.py").write_text("import os\n# import banned\n", encoding="utf-8")
    (pkg / "dirty.py").write_text("from banned.inner import thing\n", encoding="utf-8")

    offenders = find_import_offenders(pkg, {"banned", "opencode"})

    assert len(offenders) == 1
    assert "dirty.py" in offenders[0]
    assert "banned" in offenders[0]
