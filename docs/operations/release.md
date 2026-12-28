# Release Process

Releases follow [Semantic Versioning](https://semver.org/) and
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). The project version
lives in `pyproject.toml` `[project].version` (currently `0.1.0`); Flet reads
the same value for `build_version`. No git tag or GitHub Release has been
published yet, and no release workflow exists; tagging/publishing is a manual
maintainer action requiring explicit confirmation.

## Maintainer checklist

1. **Verify `main`.** Confirm all required checks (`fast`, `integration`,
   `architecture`, `test (3.11)`, `test (3.13)`) and the non-required
   `coverage`, CodeQL, and `pip-audit` checks are green on the release commit.
   Ensure the working tree is clean and no runtime/ignored files are staged.
2. **Bump version and changelog.** In a reviewed PR:
   - move `CHANGELOG.md` `[Unreleased]` entries under the new version and date;
   - update `[project].version` in `pyproject.toml` (and `[tool.flet].build_number`
     when required for Android versionCode increments);
   - update documentation counts/badges if the test suite changed (`pytest
     --collect-only`, `scripts/test_metrics.py --check`).
3. **Refresh dependency pins if needed.**
   ```bash
   uv lock
   uv export --frozen --all-extras --no-hashes --no-emit-project --output-file requirements.txt
   ```
   Commit `uv.lock` and `requirements.txt` together with any `pyproject.toml`
   dependency change; verify `pip-audit` and the full test suite locally.
4. **Local gates before tagging.**
   ```powershell
   .\.venv\Scripts\python.exe -m ruff check .
   .\.venv\Scripts\python.exe -m ruff format --check .
   .\.venv\Scripts\python.exe -m mypy . --strict
   .\.venv\Scripts\python.exe -m pytest -q --timeout=120
   .\.venv\Scripts\python.exe scripts\test_metrics.py --check
   ```
5. **Tag (maintainer, after user confirmation).**
   ```bash
   git tag -a vX.Y.Z -m "Release vX.Y.Z"
   git push origin vX.Y.Z
   ```
6. **Build the APK manually from a clean archive** (never from a dirty
   working tree), following [docs/flet-apk.md](../flet-apk.md):
   ```powershell
   git archive --format=zip --output=%TEMP%\sdd-vX.Y.Z.zip vX.Y.Z
   # extract into a clean staging directory, then:
   .\.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13
   ```
   Sign release builds with the external keystore/`FLET_ANDROID_SIGNING_*`
   values, verify the manifest (`allowBackup="false"`, no cleartext, minimal
   permissions) and `apksigner verify`, inspect `assets/app.zip`, and record
   artifact sizes/SHA256 hashes. CI intentionally does not build APKs.
7. **Publish GitHub Release** (maintainer, after confirmation):
   ```bash
   gh release create vX.Y.Z --title "vX.Y.Z" --notes-file <release-notes.md>
   ```
   Attach the verified APK(s) and hash file; do not attach `.env`, `data/`,
   `sessions.json*`, or any keystore. Signed releases/build attestations are a
   future hardening step.
8. **Post-release.** Start a fresh `[Unreleased]` section in `CHANGELOG.md`,
   verify nightly/coverage and security workflows on the release commit, and
   update any deployment using the new artifact.

## Important `/pr` caveat

The Telegram `/pr` command's existing behavior reads a repo-root `CHANGELOG.md`
from the target workdir and **deletes it** after using it as the PR body (see
`services/pull_request_service.py`). Do not rely on `/pr` to open a release PR
from a checkout where the tracked root `CHANGELOG.md` must be preserved; use
`gh pr create` (or restore the file with `git checkout -- CHANGELOG.md`
immediately afterward).

## Hotfixes

Create a `fix/*` branch from `main` (or the affected release commit), add the
regression test and minimal fix, update `[Unreleased]`/patch version, run the
full gates, merge via PR, and publish a patch tag/release (`vX.Y.Z+1`) using the
same checklist. Never rewrite published tags or force-push `main`.
