# Incident Response

Use this runbook for a suspected secret leak, unauthorized API/bot access, lost
device, host compromise, or supply-chain concern. This is a single-maintainer
project; adapt contacts to your environment and report vulnerabilities through
[SECURITY.md](../../SECURITY.md).

## 1. Identify and contain

1. **Stop the exposure.** Stop `bot.py` and `api_main.py` if an attacker may have
   active access, or block the tunnel/reverse proxy and firewall the host.
   Remember `/update` and launchers only restart the local bot; they do not
   revoke credentials.
2. **Revoke tokens, not just files.** Rotate `TELEGRAM_BOT_TOKEN` (BotFather),
   revoke device tokens via loopback `POST /v1/pairing/revoke {"client_id": ...}`,
   revoke/re-issue chat tokens with `scripts/provision_chat_token.py revoke` /
   `issue`, and rotate `OPENCODE_PASSWORD`/`OPENAI_API_KEY` if exposed. See
   [secret-rotation.md](secret-rotation.md).
3. **Contain the network path.** Confirm the API is bound to loopback
   (`API_HOST=127.0.0.1`), the OpenCode engine (`127.0.0.1:4096`) is not exposed,
   `/metrics` is not public, and the reverse proxy only publishes `/v1` with TLS.
   Remove any cleartext/HTTP tunnel or `OPENCODE_SERVER_ALLOW_REMOTE=1` left
   enabled.
4. **Preserve evidence before cleanup.** Do not overwrite logs or delete runtime
   files until copies are saved (see below).

## 2. Preserve evidence

Copy the following to an encrypted evidence directory outside the repo, and
record hashes (`Get-FileHash -Algorithm SHA256` or `sha256sum`):

- `bot.log`, `bot.log.1`..`bot.log.3`, and any `bot.log.archive-*` (rotating
  logs, 5 MB × 3 by default; may contain masked identifiers and event metadata);
- `sessions.json` (and `.bak*`/`.corrupt-*` if present);
- `data/telegram_tokens.json`, `data/api_tokens.db`, `data/api_state.db`
  (hashed tokens and event history; handle as sensitive);
- reverse-proxy/tunnel access logs and system authentication logs;
- exact commit SHA (`git rev-parse HEAD`), `.env.example`/config shape (redact
  values), and `gh run list` / workflow run links if CI is involved.

Never copy real secrets into an issue, pull request, or chat; redact tokens,
chat ids beyond masked forms, and API keys in reports.

## 3. Assess impact

- Which credentials were exposed and what can they authorize?
  - `TELEGRAM_BOT_TOKEN`: control of the bot; can send/read Telegram updates
    for that bot. Does not directly grant API bearer tokens.
  - Chat/device bearer tokens: API `/v1` access under the pinned identity,
    including prompts, session metadata, files allowed by workdir guards, and
    permission decisions until revoked.
  - `OPENCODE_PASSWORD`: OpenCode server API on loopback (if port reachable);
    rotate and restart the engine.
  - `OPENAI_API_KEY`: provider billing/transcription; revoke at provider.
  - APK signing key: ability to sign updates trusted by existing installs.
- What data could be read or changed? `sessions.json` holds session metadata
  and settings; prompts/history live in OpenCode's database and API state
  event log/idempotency records under `data/`; the host filesystem under the
  configured workdir may contain source code.
- Check `git status`, recent commits, workflow runs, and branch protections for
  unauthorized repository changes.

## 4. Eradicate and recover

1. Patch the root cause (code fix, config change, dependency update) from a
   clean checkout of `main`; do not reuse a possibly tampered build artifact.
2. Rotate all credentials that were present on the host, not only the one that
   leaked; a compromised host can read `.env`, `data/`, browser sessions, and
   `~/.ssh`.
3. Restore runtime state from a known-good backup if tampering is suspected;
   see [backup-restore.md](backup-restore.md). Rebuild the APK from a clean
   `git archive` and run the checklist in [docs/flet-apk.md](../flet-apk.md).
4. Restart in order: `api_main.py`, verify loopback `/v1/health`, then
   `bot.py`/APK; confirm old credentials are rejected and logs show no new
   anomalies.
5. For dependency or workflow compromise: review `uv.lock`/`requirements.txt`
   and workflow diffs, rotate GitHub auth, check `gh run list` for unexpected
   runs, and re-run `pip-audit`, CodeQL, and the full test suite.

## 5. Notify and follow up

- If the issue affects users or the public repository, publish a GitHub
  Security Advisory with impact, affected versions, fixes, and mitigations.
- Record a private timeline (UTC): detection, containment, evidence, rotation,
  recovery, verification, and follow-up actions. Do not include secret values.
- Add or update automated guards/tests (for example docs-copy, APK security, or
  workflow checks) and this runbook/threat model so the failure mode is less
  likely to recur.
- If operator credentials or tokens in Telegram were exposed, consider
  enabling 2FA/passkeys on GitHub, reviewing SSH/GPG keys and authorized apps,
  and checking Telegram active sessions.

## Quick reference

| Situation | First actions |
| --- | --- |
| Token leaked in chat/screenshot | Revoke/re-issue affected token(s); check logs for use; rotate sibling secrets if host exposure is possible |
| Lost Android device | Revoke that device `client_id` via loopback; re-pair new device; rotate host secrets only if device had access to host files |
| API reachable from Internet without TLS | Block tunnel/proxy path immediately; bind `API_HOST=127.0.0.1`; rotate tokens/password; review logs for unauthorized calls |
| Suspicious workflow/dependency change | Disable/revoke GitHub sessions and tokens; revert via reviewed PR; pin/lock review; re-run security workflows |
