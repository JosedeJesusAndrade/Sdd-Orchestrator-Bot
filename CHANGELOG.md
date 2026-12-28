# Changelog

All notable changes to this project are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project adheres to [Semantic Versioning](https://semver.org/). No git
tag or GitHub Release has been published yet for `0.1.0`; see
[docs/operations/release.md](docs/operations/release.md) for the release
checklist.

## [Unreleased]

### Added

- Repository governance: `SECURITY.md`, `CONTRIBUTING.md`,
  `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1), `CODEOWNERS`, issue forms,
  pull request template, and `.editorconfig`.
- Supply-chain automation: `uv.lock` + exported `requirements.txt` constraints
  used by CI, pinned GitHub Actions commit SHAs, Dependabot configuration,
  CodeQL workflow, and a non-required `pip-audit` workflow.
- Packaging metadata in `pyproject.toml` (`[build-system]`, license expression,
  authors, URLs, classifiers, readme) and a canonical GPL-3.0 `LICENSE` with a
  separate `NOTICE`.
- Documentation index (`docs/README.md`) and operations runbooks under
  `docs/operations/` (backup/restore, secret rotation, incident response,
  threat model, release process).
- CI hardening: explicit read-only token permissions, concurrency groups, job
  timeouts, and a coverage report/threshold gate in the nightly workflow.

### Changed

- `.gitignore` now ignores only generated/local files explicitly
  (`docs/index.html`, `docs/architecture-flow.svg`, `docs/pyramid-audit/*.txt`,
  `docs/pyramid-audit/*.tsv`, `docs/GUIA-VISUAL.md`, `/tmp/`); new source docs
  under `docs/` are tracked normally. Added tooling cache/coverage ignores and
  runtime corrupt-session backups.
- Moved `get_chat_id.py` to `scripts/get_chat_id.py` and updated docs/tooling
  references.
- README and `DOCUMENTACION.md` counts and badges synced to the current suite
  (2501 collected, 2495 passed / 6 skipped on Windows; guardrails 5.36% WARN;
  Python `>=3.11`); fixed the misplaced `3.5` heading placement and expanded
  repository-structure references.
- Pre-commit mypy hook dependencies pinned to exact versions.

### Removed

- Tracked one-off Notion script `tmp/create_bugfix_page.py` and `tmp` from the
  setuptools package list.

### Known issues

- `pip-audit` reports `CVE-2026-137940` in `pillow==13.0.0` (transitive via
  `flet-platform-assets` in the dev-only `workshop` extra). There is no fixed
  pillow release on PyPI as of 2026-12-28; the advisory is a local `ImageMath`
  divide/modulo crash not reachable from project code. The `security.yml`
  workflow carries a documented temporary `--ignore-vuln` and Dependabot will
  pick up the patched release when available.

## [0.1.0] - 2026-12-28

Initial versioned baseline (no tag published yet).

### Added

- Frontend-agnostic core (`services/`) with HTTP/SSE `/v1` API as the product
  and a two-process split: `api_main.py` owns the core, session guard, and
  OpenCode engine lifecycle; `bot.py` is a thin Telegram fallback client.
- Shared Flet UI (`flet_app/`) shipped as the Android APK (manual build) with
  a dev-only desktop/web workshop and exchange-only device pairing.
- OpenCode v2-only adapter (HTTP `/api/*` server default, CLI rollback),
  permissions, model catalog, workdir explorer, and streaming responses.
- Durable API state database (idempotency + SSE event log), hashed device
  tokens, per-chat Telegram tokens, and loopback-only admin provisioning.
- Test pyramid hardening with tier markers, architecture/import guardrails,
  APK security/build guards, documentation copy guards, and CI matrix
  (Python 3.11/3.13) plus nightly E2E/coverage workflows.
- ADRs 0001–0003 documenting the frontend-agnostic core, conversation keys,
  and APK-first/workshop/Telegram fallback hierarchy.
