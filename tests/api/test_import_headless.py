"""Headless import proof (task 1.7 / G7).

``import api`` must succeed in an environment where ``flet`` is unavailable.
The API package depends only on the frontend-agnostic core plus fastapi/pydantic,
never on the GUI framework.
"""

from __future__ import annotations

from tests.seam_support import run_python

_BLOCKER = (
    "import sys\n"
    "class _Blocker:\n"
    "    def find_spec(self, name, path=None, target=None):\n"
    "        if name == 'flet' or name.startswith('flet.'):\n"
    "            raise ImportError('flet unavailable (headless test)')\n"
    "        return None\n"
    "sys.meta_path.insert(0, _Blocker())\n"
)


def test_import_api_is_headless_and_flet_free() -> None:
    """With ``flet`` blocked, importing ``api`` still resolves and builds an app.

    Even where flet is installed, ``import api`` must not pull it (or telegram)
    into ``sys.modules``.
    """
    script = (
        _BLOCKER
        + "import api\n"
        + "from types import SimpleNamespace\n"
        + "from api.app import create_app\n"
        + "core = SimpleNamespace(backend='server', parallel_enabled=True, max_concurrent_turns=3)\n"
        + "app = create_app(core)\n"
        + "print(type(app).__name__)\n"
        + "print('flet' in sys.modules)\n"
    )
    result = run_python(script)
    assert result.returncode == 0, result.stderr
    lines = result.stdout.strip().splitlines()
    assert lines[0] == "FastAPI"
    assert lines[1] == "False"

    normal = run_python(
        "import sys\nimport api\nprint('flet' in sys.modules)\nprint('telegram' in sys.modules)\n"
    )
    assert normal.returncode == 0, normal.stderr
    assert normal.stdout.strip().splitlines() == ["False", "False"]
