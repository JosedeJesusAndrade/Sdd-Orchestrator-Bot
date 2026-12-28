# Contributing

Thanks for considering a contribution. This is a personal project maintained by
one operator, but focused issues and small, well-tested pull requests are
welcome. By participating you agree to follow the
[Code of Conduct](CODE_OF_CONDUCT.md).

## Before you start

- Security issues: follow [SECURITY.md](SECURITY.md) and report privately.
- Never commit real secrets or runtime state: `.env`, `data/`, `sessions.json*`,
  `bot.log*`, keystores (`*.jks`, `*.keystore`, `*.p12`), APK/AAB artifacts, or
  generated local docs (`docs/index.html`, `docs/pyramid-audit/*.txt|*.tsv`).
  Use placeholders in tests and documentation.
- Do not weaken the architecture, test-pyramid, APK-security, or documentation
  copy guards; fix the underlying issue instead.
- Keep production runtime behavior unchanged unless the change explicitly targets
  it and includes tests.

## Development setup

Requires Python 3.11+ (CI covers 3.11, 3.12, and 3.13; the manual APK build
uses Python 3.13). Windows and POSIX are both supported.

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev,workshop]"
.\.venv\Scripts\python.exe -m pip install pre-commit
.\.venv\Scripts\pre-commit.exe install
```

```bash
# POSIX
python3 -m venv .venv
.venv/bin/python -m pip install -e ".[dev,workshop]"
.venv/bin/python -m pip install pre-commit
.venv/bin/pre-commit install
```

Extras: `dev` (ruff, mypy, pytest, pytest-asyncio, pytest-timeout), `gui`
(`flet==1.0.3` for the shared UI/APK), `workshop` (Flet CLI/desktop/web for the
dev-only workshop), `nightly` (`pytest-cov==6.0.0`). The full local test suite
only needs `dev` + `gui`/`workshop`.

### Pinned dependencies and lockfile

`uv.lock` is the canonical dependency resolution (all extras, cross-platform)
and `requirements.txt` is the generated constraints file consumed by CI. To
refresh them after changing dependencies:

```bash
uv lock
uv export --frozen --all-extras --no-hashes --no-emit-project --output-file requirements.txt
```

CI installs with `pip install -e ".[dev,gui]" -c requirements.txt` so versions
stay deterministic without changing the documented editable workflow. Do not
hand-edit `requirements.txt`; change `pyproject.toml` and regenerate.

## Checks

Run these before opening a pull request (CI runs the same gates):

```powershell
.\.venv\Scripts\python.exe -m ruff check .
.\.venv\Scripts\python.exe -m ruff format --check .
.\.venv\Scripts\python.exe -m mypy . --strict
.\.venv\Scripts\python.exe -m pytest -q --timeout=120
.\.venv\Scripts\python.exe scripts\test_metrics.py --check
```

Useful focused commands:

```powershell
# Fast subset (no subprocess, network, or engine)
.\.venv\Scripts\python.exe -m pytest tests/ -m "not slow and not integration and not architecture and not e2e" --timeout=120
# Tier subsets
.\.venv\Scripts\python.exe -m pytest tests/ -m integration --timeout=120
.\.venv\Scripts\python.exe -m pytest tests/ -m architecture --timeout=120
# E2E opt-in
$env:RUN_ENGINE_HARNESS = "1"; .\.venv\Scripts\python.exe -m pytest tests/e2e -m e2e --timeout=0
```

Required CI checks on `main`: `fast` (ruff, mypy, fast tests), `integration`,
`architecture`, `test (3.11)`, and `test (3.13)`. `nightly.yml` runs E2E and
coverage; `codeql.yml` and `security.yml` (pip-audit) are additional
non-required security checks. See [docs/governance.md](docs/governance.md) for
the test pyramid rules and bands.

## Tests and documentation

- Every test must have exactly one pyramid category marker (`unit`,
  `component`, `integration`, `architecture`, `static`, or `e2e`); `slow` is
  orthogonal. Follow the definitions in `docs/governance.md`.
- Add or update tests for behavior changes; fix docs when commands, paths,
  counts, or configuration change.
- User-facing documentation (`README.md`, `DOCUMENTACION.md`, `docs/flet-apk.md`)
  is written in Spanish (neutral register, no voseo). Code, identifiers,
  comments, commit messages, and new contributor/operations docs are in
  English. Keep documentation copy consistent with the guards in
  `tests/test_documentation_copy.py`.
- Record architectural decisions as an ADR under `docs/adr/`.
- Keep docs strategy: source docs under `docs/` are tracked; generated/local
  artifacts (`docs/index.html`, `docs/architecture-flow.svg`,
  `docs/pyramid-audit/*.txt|*.tsv`, `docs/GUIA-VISUAL.md`) are ignored. See
  [docs/README.md](docs/README.md).

## Commits and pull requests

- Use [Conventional Commits](https://www.conventionalcommits.org/):
  `feat:`, `fix:`, `docs:`, `test:`, `chore:`, `ci:`, `refactor:`, `perf:`,
  `style:`.
- Keep each pull request focused on one change; fill in the PR template with
  test evidence and note any docs/CHANGELOG updates.
- `main` is protected with required status checks. Do not force-push or bypass
  the ruleset unless you are the maintainer and it is explicitly justified.
- Changes to dependencies should be accompanied by a regenerated lockfile and
  `requirements.txt`; workflow actions stay pinned to full commit SHAs with a
  readable version comment.

## Releases

Releases follow [Semantic Versioning](https://semver.org/) and
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). See
[docs/operations/release.md](docs/operations/release.md) for the maintainer
checklist. Do not create tags or GitHub Releases without maintainer action.
