"""Unit tests for the AST import scanner (T4.4 / R-LEAK-03).

The boundary tests depend on this helper reporting REAL imports only: words in
comments, strings or docstrings must never trigger a false positive.
"""

from __future__ import annotations

from pathlib import Path

from tests.import_scan import find_import_offenders, imported_modules


def _write(directory: Path, source: str) -> Path:
    directory.mkdir()
    path = directory / "sample.py"
    path.write_text(source, encoding="utf-8")
    return path


def test_import_scan_contract(tmp_path: Path) -> None:
    path = _write(
        tmp_path / "plain",
        "import os\n"
        "import a.b.c\n"
        "from pathlib import Path\n"
        "from json.decoder import JSONDecoder\n",
    )

    assert imported_modules(path) == {"os", "a", "pathlib", "json"}

    noisy = _write(
        tmp_path / "noisy",
        '"""Module docstring mentioning `import evil` and `from evil import x`."""\n'
        "# import pwned\n"
        "value = 'from pwned import y'\n"
        "other = \"import pwned\"\n"
        "import os\n",
    )

    assert imported_modules(noisy) == {"os"}

    relative = _write(
        tmp_path / "relative",
        "from . import sibling\n"
        "from .pkg import thing\n"
        "from ..other import thing2\n",
    )

    assert imported_modules(relative) == set()

    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "clean.py").write_text("import os\n# import banned\n", encoding="utf-8")
    (pkg / "dirty.py").write_text("from banned.inner import thing\n", encoding="utf-8")

    offenders = find_import_offenders(pkg, {"banned", "opencode"})

    assert len(offenders) == 1
    assert "dirty.py" in offenders[0]
    assert "banned" in offenders[0]
