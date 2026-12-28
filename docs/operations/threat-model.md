# Threat Model

This note summarizes the practical threat model for the current single-host
deployment (API `/v1` as the product, Android APK as primary client, dev-only
Flet workshop, Telegram fallback). It is intentionally concise and aligned with
the code and CI controls in this repository; update it when trust boundaries or
authentication change.

## Assets

- Secrets in `.env`: Telegram bot token, OpenCode Basic-auth password,
  optional OpenAI API key.
- Runtime state: `sessions.json` (session metadata/settings), OpenCode history
  database (local engine data), `data/api_state.db` (idempotency + durable SSE
  event payloads), `data/api_tokens.db` (token hashes and client metadata),
  `data/telegram_tokens.json` (plaintext per-chat bearer tokens).
- Device-side APK/workshop storage (`FLET_APP_STORAGE_DATA`: token, URL, cursor)
  and APK signing keystore/`FLET_ANDROID_SIGNING_*` values outside the repo.
- Source code and release integrity: repository history, workflows, lockfile,
  dependency constraints, and manually built APK artifacts.
- Host filesystem reachable through agent workdirs and tools.

## Trust boundaries and controls

| Boundary | Entry point | Existing controls |
| --- | --- | --- |
| Internet / tunnel → API | Reverse proxy HTTPS → loopback `127.0.0.1:8000` | Loopback bind by default; TLS terminated at proxy/tunnel ([docs/api/tls-reverse-proxy.md](../api/tls-reverse-proxy.md)); bearer auth on `/v1` except open health/pairing exchange; CORS allow-list empty by default; `/metrics` and `/v1/ready` require bearer; admin/pairing-code routes restricted to loopback; no cleartext in production. |
| Android APK / workshop → API | HTTPS `/v1` HTTP/SSE | Exchange-only pairing on device (`POST /v1/pairing/exchange`); 6-hex single-use code with `API_PAIRING_TTL` (default 300 s); token returned once; identity pinned to `api:{client_id}`; APK requires `https://`, rejects loopback, standard TLS (`verify=False`/`CERT_NONE` forbidden by guards), `allowBackup="false"`, no cleartext, minimal permissions, storage under `FLET_APP_STORAGE_DATA`; workshop is dev-only and flagged `FLET_APP_RUNTIME=workshop`. |
| Telegram → bot → API | Telegram Bot API polling + HTTP/SSE to local API | `ALLOWED_CHAT_IDS` allow-list; per-chat bearer token issued from loopback only, hash stored in `api_tokens.db`, plaintext in `data/telegram_tokens.json`; identity derived only from bearer (`telegram:{chat_id}`), delegation headers ignored; admin routes loopback-only; bot is a thin client without DB/engine/lock access. |
| API → OpenCode engine | Loopback `127.0.0.1:4096` (`/api/*`, v2) | Basic auth with fixed user `opencode` and `OPENCODE_PASSWORD` (legacy fallback supported); loopback-only unless `OPENCODE_SERVER_ALLOW_REMOTE=1` with TLS/firewall; API supervises only instances it started; engine status/version validated (`GET /api/info`, version >=2); passwords never logged. |
| Agent permissions / workdir | Prompts, permissions, explorer | Human approval flow per conversation over SSE (fail closed without presenters, no cross-chat broadcast); workdir perimeter protects home directory and symlink escapes; concurrency limits (`API_MAX_CONCURRENT_TURNS`, optional per-client cap) reject excess with `409`. |
| Host filesystem | `.env`, `data/`, `sessions.json*`, logs, backups | `.gitignore` excludes secrets/runtime/generated docs; single writer/guard for `sessions.json`; atomic writes and corrupt-file backup; POSIX `0600` for `telegram_tokens.json` (Windows ACL best-effort); logs mask chat/conversation keys and redact credentials; secret scanning/guards in tests (`tests/test_apk_security.py`) prevent tracked env files, keystores, and token patterns. |
| GitHub / CI / supply chain | `main`, PRs, workflows | Protected ruleset with required checks (`fast`, `integration`, `architecture`, `test (3.11)`, `test (3.13)`); workflows use `permissions: contents: read` (CodeQL adds `security-events: write`), concurrency, timeouts, no `pull_request_target`/untrusted interpolation, actions pinned to full commit SHAs; `uv.lock` + `requirements.txt` constraints pin Python deps; `pip-audit` and CodeQL workflows; Dependabot for pip and GitHub Actions; `.github/CODEOWNERS`; SECURITY.md private reporting. |

## Threat scenarios and residual risks

- **Bearer token theft/replay (chat or device).** Stolen plaintext token works
  until revoked; tokens have no expiry. Mitigations: TLS, token hashing at rest
  for device tokens, loopback-only provisioning, revocation endpoints, secret
  rotation runbook, and keeping `data/telegram_tokens.json` owner-only. Residual:
  no built-in rate limiting/expiry on `/v1`; rely on TLS, revocation, and proxy
  controls.
- **Exposed API/engine by operator misconfiguration.** Publishing `API_PORT` or
  `127.0.0.1:4096` without TLS, setting `API_HOST=0.0.0.0`, or public
  `/metrics` breaks the intended boundary. Mitigations: loopback defaults,
  explicit `OPENCODE_SERVER_ALLOW_REMOTE=1` opt-in, docs/TLS guidance, and
  reverse-proxy examples restrict admin routes. Residual: configuration is the
  operator's responsibility.
- **Host compromise.** Malware or another local user can read `.env`, token
  stores, session/event databases, and the workdir. Mitigations: OS user
  isolation, disk encryption, backups, rotation runbook. Residual: application
  cannot protect against a compromised OS account.
- **Prompt/agent misuse.** An authorized user can direct the agent to act in
  allowed workdirs; OpenCode permissions are human-approved in interactive
  modes, while CLI non-interactive mode auto-rejects permissions (documented
  limitation). Mitigations: allow-list, per-conversation permissions, workdir
  perimeter, concurrency limits. Residual: no sandbox beyond OpenCode's
  permission model; review prompts and workdirs.
- **Supply chain / dependency compromise.** PyPI or upstream dependency
  compromise remains possible even with pinned versions; `requirements.txt`
  pins versions without hashes, and the build-system pins setuptools. Actions
  are pinned by SHA and updated via Dependabot. Residual: no signed releases or
  build attestations yet; APK builds are manual and unsigned for release until
  the maintainer supplies an external keystore. Known advisory as of
  2026-12-28: `pillow==13.0.0` (`CVE-2026-137940`, transitive via
  `flet-platform-assets` in the `workshop` extra, no fixed upstream release
  yet; local `ImageMath` crash not reachable from project code) — tracked with a
  documented temporary `pip-audit` ignore until Dependabot picks up a fix.
- **Repository governance/bus factor.** Single maintainer; ruleset currently
  allows admin bypass always and does not require a pull request/review; stale
  branches/PR may obscure state. Mitigations: CODEOWNERS, governance docs,
  required CI checks, SECURITY policy, changelog. Residual: account compromise
  or maintainer unavailability; consider requiring PR/review and removing
  permanent admin bypass when a second maintainer exists.
- **Release integrity.** No git tags or GitHub Releases exist yet for `0.1.0`;
  APKs are built manually from a clean `git archive` and verified with the
  checklist in [docs/flet-apk.md](../flet-apk.md). Signed releases/attestations
  and release automation remain future work.
- **Fuzzing/coverage gaps.** Architecture, pyramid, docs-copy, and APK security
  guards plus the full test suite run in CI, but there are no fuzz targets for
  SSE/JSON parsers. Treat as strategic hardening, not an active exploit known
  today.

## Review triggers

Update this threat model when adding an authentication method, exposing a new
route, changing token storage/expiry, enabling remote engine access, adding a
release workflow, or changing the trust boundary of the APK/workshop.
