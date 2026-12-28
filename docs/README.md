# Documentation Index

This directory holds the project's tracked source documentation. Generated and
personal local artifacts are intentionally ignored by git (see the bottom of
this page); source docs under `docs/` are tracked normally — create new docs
without `-f`.

## Getting started

- [README.md](../README.md) — overview, quickstart, APK/workshop/Telegram
  hierarchy, architecture summary, test strategy, and links.
- [DOCUMENTACION.md](../DOCUMENTACION.md) — full technical reference in Spanish:
  configuration, sessions, OpenCode v2 backend, commands, permissions, logging,
  tests, CI, security, troubleshooting, and repository layout.
- [CONTRIBUTING.md](../CONTRIBUTING.md) — development setup, lockfile workflow,
  checks, commit/PR conventions, and release process.
- [SECURITY.md](../SECURITY.md) — supported versions and private vulnerability
  reporting.
- [CODE_OF_CONDUCT.md](../CODE_OF_CONDUCT.md) — Contributor Covenant 2.1.
- [CHANGELOG.md](../CHANGELOG.md) — Keep a Changelog history.
- [NOTICE](../NOTICE) and [LICENSE](../LICENSE) — project copyright notice and
  canonical GPL-3.0 license text (project is `GPL-3.0-or-later`).

## Architecture and API

- [docs/adr/](adr/) — architecture decision records:
  - [ADR 0001 — Frontend-agnostic core](adr/0001-frontend-agnostic-core.md)
  - [ADR 0002 — Opaque conversation key](adr/0002-conversation-key.md)
  - [ADR 0003 — APK-first, dev workshop, Telegram fallback](adr/0003-apk-first-workshop-telegram.md)
- [docs/api/](api/) — the `/v1` contract and integration guides:
  - [contract.md](api/contract.md) — HTTP/SSE contract, auth, idempotency, event log
  - [pairing.md](api/pairing.md) — pairing and chat-token provisioning/revocation
  - [target-architecture.md](api/target-architecture.md) — target architecture
  - [tls-reverse-proxy.md](api/tls-reverse-proxy.md) — TLS, Caddy/nginx, exposed routes
  - [engine-validation.md](api/engine-validation.md) — OpenCode v2 validation probes
- [docs/flet-apk.md](flet-apk.md) — manual APK build, storage, TLS, onboarding,
  signing, and device checklist.
- [docs/governance.md](governance.md) — ruleset, CI jobs, budgets, and test
  pyramid bands.

## Operations

- [docs/operations/README.md](operations/README.md) — runbook index:
  - [backup-restore.md](operations/backup-restore.md)
  - [secret-rotation.md](operations/secret-rotation.md)
  - [incident-response.md](operations/incident-response.md)
  - [threat-model.md](operations/threat-model.md)
  - [release.md](operations/release.md)

## Test pyramid audits

- [docs/pyramid-audit/summary.md](pyramid-audit/summary.md) — original
  characterization audit context.
- Tracked dispositions: `baseline.md`, `characterization-dedupe-inventory.md`,
  `dedupe-inventory.md`, `private-asserts-inventory.md`,
  `slow-tests-disposition.md`.
- Generated inventories (`*.txt`, `*.tsv`) are ignored and remain local.

## Screenshots

- [docs/screenshots/](screenshots/) — four JPG captures used by the README.

## Ignored / local-only artifacts

These paths are ignored by `.gitignore` and are not part of a clean checkout:

- `docs/index.html` — generated local guide/dashboard; keep it out of git and
  link or publish it as an external artifact if needed.
- `docs/architecture-flow.svg` — external agent artifact.
- `docs/pyramid-audit/*.txt` and `docs/pyramid-audit/*.tsv` — generated audit
  inventories.
- `docs/GUIA-VISUAL.md` — personal local visual guide (not tracked).
- `/tmp/` — local scratch; runtime state (`sessions.json*`, `data/`, `bot.log*`,
  `.env`) stays ignored as documented in the root `.gitignore`.

## Writing docs

- User-facing product docs (`README.md`, `DOCUMENTACION.md`, `docs/flet-apk.md`,
  existing `docs/api/*.md`) are written in Spanish using a neutral register (no
  voseo). Code, identifiers, commit messages, and new contributor/operations
  docs are written in English.
- Copy guards in `tests/test_documentation_copy.py` and
  `tests/test_opencode_v2_static_guards.py` scan the tracked docs; keep commands,
  paths, counts, and environment-variable names in sync with the code.
- Record architectural decisions as numbered ADRs under `docs/adr/`.
