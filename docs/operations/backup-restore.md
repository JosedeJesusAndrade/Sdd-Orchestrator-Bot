# Backup and Restore

This runbook covers the local runtime state of a single-host deployment. All
paths below are relative to the repository root unless overridden by an
environment variable.

## What to back up

| Path | Contents | Sensitivity | Notes |
| --- | --- | --- | --- |
| `sessions.json` | Session state per conversation (`telegram:*`, `api:*`), active session, model, settings | High (prompts/session titles/workdirs) | Single writer: `api_main.py`. Path can be overridden by `FLET_APP_STORAGE_DATA` (`<storage>/sessions.json`). |
| `sessions.json.bak`, `sessions.json.bak-*` | Pre-migration backups written by `SessionStore` | High | Optional history; `sessions.json.bak` is written once before migration rewrites. |
| `data/telegram_tokens.json` | Plaintext per-chat Telegram bearer tokens (`ChatTokenStore`) | Critical (bearer secrets) | Atomic writes; POSIX mode `0600`; Windows ACL best-effort. Never commit. |
| `data/api_tokens.db` | Hashed device/chat tokens (`sha256`), client ids, identities, revocation and last-seen metadata | High | SQLite; default `API_TOKENS_PATH`. A stolen DB does not reveal plaintext tokens. |
| `data/api_state.db` | Prompt idempotency records and durable SSE event log (`API_STATE_DB`) | High (conversation event payloads) | SQLite in WAL mode; may have `-wal`/`-shm` siblings while the API is running. |
| `data/engine_capacity.json`, `data/engine_validation_report.json` | Optional engine capacity verdict/report | Low | Regenerable with `scripts/engine_validation.py`. |
| `.env` | `TELEGRAM_BOT_TOKEN`, `ALLOWED_CHAT_IDS`, `OPENCODE_PASSWORD` (or legacy `OPENCODE_SERVER_PASSWORD`), `OPENAI_API_KEY`, API settings | Critical | Back up separately, encrypted, outside the repo and outside any APK artifact. Prefer a password manager/secret vault. |
| APK signing keystore (`*.jks`/`*.keystore`/`*.p12`) and `FLET_ANDROID_SIGNING_*` values | Release signing material | Critical | Stored outside the repo by policy; back up offline. Losing it prevents updating a published app with the same identity. |
| Device-side Flet storage (`FLET_APP_STORAGE_DATA/flet_client.json`, `flet_client_config.json`) | APK/workshop token, URL, cursor state | Critical | `allowBackup="false"` on Android; device backup is not a substitute for re-pairing. Device tokens are hashed in `api_tokens.db`, so a lost device is recovered by revoking and re-pairing. |

Do **not** back up `sessions.json.lock`, `sessions.json.tmp`, `bot.log*`,
`.bot.log.swp`, `.venv/`, caches, or APK build directories as state. Logs may be
useful for incident evidence, not for restore.

## Consistent snapshot

Preferred: quiesce the writers so files cannot change mid-copy.

1. Stop `bot.py` (or close the `launcher.bat` bot window) and stop `api_main.py`
   (Ctrl+C / SIGTERM). `api_main.py` is the only writer of `sessions.json` and
   owns the session lock; the bot is a client.
2. Create a timestamped backup directory outside the repo, for example:
   `%USERPROFILE%\Backups\sdd-orchestrator\2026-12-28T120000`.
3. Copy `sessions.json`, `sessions.json.bak*` (optional), `data/telegram_tokens.json`,
   `data/api_tokens.db`, `data/api_state.db` (plus `-wal`/`-shm` only if you
   copied while running), and the optional engine files. Copy `.env` and signing
   material to a separate encrypted location.
4. Restrict access to the backup directory to your user account; encrypt it at
   rest and store at least one offline copy. Suggested retention: 7 daily,
   4 weekly, 3 monthly snapshots.
5. Validate the copy:
   - `Get-Content backup\sessions.json -Raw | ConvertFrom-Json` succeeds;
   - `python -c "import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('PRAGMA integrity_check').fetchone())" backup\api_state.db` prints `ok` (repeat for `api_tokens.db`).

Online alternative (no downtime): `sessions.json` is replaced atomically, so a
plain copy is normally valid, but SQLite files must be copied with SQLite's
backup mechanism to include uncheckpointed WAL pages. With the API running you
can use Python's `sqlite3` backup API (or the `sqlite3` CLI `.backup` command)
for `data/api_state.db` and `data/api_tokens.db`, and copy
`data/telegram_tokens.json` via read. Stop the processes if you need a
guaranteed cross-file consistent point (for example, token DB and token JSON
matching).

## Restore

1. Stop `bot.py` and `api_main.py` so nothing writes during restore.
2. Restore `sessions.json`, `data/telegram_tokens.json`, `data/api_tokens.db`,
   and `data/api_state.db` into their configured paths (`SESSION_DB` /
   `FLET_APP_STORAGE_DATA`, `API_TOKENS_PATH`, `API_STATE_DB`). If restoring
   while the API is stopped, remove leftover `data/api_state.db-wal` /
   `-shm` files that do not belong to the restored snapshot.
3. Reapply file permissions: POSIX `chmod 600 .env data/telegram_tokens.json`
   and owner-only access for the SQLite files and backup directory; Windows
   verify ACLs on `.env`, `data/`, and backups.
4. Do not restore `sessions.json.lock`. Start `api_main.py` first. If it exits
   with `session_store_locked`, another process still holds the guard: find and
   stop that process rather than deleting the lock blindly. Remove
   `sessions.json.lock` only when you are certain no `api_main.py` process is
   running (for example, after a hard power loss).
5. Start `bot.py` (or `launcher.bat`) after the API is healthy.

## Post-restore validation

```powershell
curl.exe -s http://127.0.0.1:8000/v1/health
# {"status":"ok","uptime":...,"version":"0.1.0"}
```

- Send `/status` in Telegram and/or reconnect the APK; existing device tokens
  should still work if `api_tokens.db` was restored.
- If `telegram_tokens.json` was lost but `api_tokens.db` survived, old chat
  tokens still validate; re-provision persisted entries for the bot with
  `scripts/provision_chat_token.py revoke <client_id>` and `issue <chat_id>`.
- If both token stores were lost, revoke/re-pair devices and re-issue chat
  tokens; see [secret-rotation.md](secret-rotation.md).
- Event-log replay is best-effort only within `API_EVENT_LOG_MAX_EVENTS`
  (default 512) and `API_EVENT_LOG_TTL_SECONDS` (default 24 h); clients resync
  when history is unavailable, so losing `api_state.db` loses idempotency
  records (a retried `client_msg_id` can duplicate a turn after restore) and
  recent replay, but not session state.

## Failure notes

- An unreadable/corrupt `sessions.json` is moved aside automatically to
  `sessions.json.corrupt-<timestamp>` and replaced with an empty store on next
  start; preserve that file, restore a known-good backup or repair the JSON,
  then restart the API.
- Never copy a production `.env`, token DB/JSON, or device storage into the
  repository, an issue, a PR, or an APK build artifact.
