## Summary

<!-- What does this change and why? Link related issues with "Closes #NN". -->

## Type of change

- [ ] `feat` — new behavior
- [ ] `fix` — bug fix
- [ ] `docs` — documentation only
- [ ] `test` — tests only
- [ ] `refactor` / `perf` / `style`
- [ ] `chore` / `ci` — tooling, dependencies, or workflows

## Verification

<!-- Paste exact commands and results. -->

- [ ] `ruff check .`
- [ ] `ruff format --check .`
- [ ] `mypy . --strict`
- [ ] Focused tests for touched code
- [ ] Full suite: `pytest -q --timeout=120` (or explain why not run)
- [ ] `scripts/test_metrics.py --check` (if test markers/counts changed)

## Checklist

- [ ] No secrets, tokens, `.env`, runtime data (`sessions.json*`, `data/`, `bot.log*`), keystores, or generated docs (`docs/index.html`) included.
- [ ] Architecture, test-pyramid, APK-security, and docs-copy guards are not weakened.
- [ ] Docs updated where behavior, paths, commands, or counts changed (Spanish copy in README/DOCUMENTACION; no voseo).
- [ ] `CHANGELOG.md` updated under `[Unreleased]` for user-visible changes.
- [ ] Dependency changes include regenerated `uv.lock` and `requirements.txt`.
- [ ] New workflows/actions are pinned to full commit SHAs with a version comment and least-privilege `permissions`.
