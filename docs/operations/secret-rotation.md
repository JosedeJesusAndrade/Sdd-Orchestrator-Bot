# Secret Rotation

Secrets live in `.env` (ignored, never committed), local runtime stores under
`data/`, device storage, and external provider dashboards. Generate random
values with a cryptographic source, for example:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Do not paste secrets into shell history, issues, PRs, logs, or chat. Rotate
immediately if a secret may have appeared in a screenshot, log, backup shared
insecurely, or compromised host.

## Inventory

| Secret | Location | Used by |
| --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | `.env` | `bot.py` (Telegram fallback) |
| `OPENCODE_PASSWORD` (legacy fallback `OPENCODE_SERVER_PASSWORD`) | `.env` | `api_main.py` / OpenCode server supervisor and server Basic auth |
| `OPENAI_API_KEY` | `.env` | Voice transcription (Whisper) when enabled |
| Per-chat Telegram bearer tokens | `data/telegram_tokens.json` (plaintext, `0600` on POSIX) and hashed rows in `data/api_tokens.db` | `bot.py` HTTP/SSE client and API auth |
| Device/API bearer tokens (APK/workshop) | hashed in `data/api_tokens.db`; plaintext in `FLET_APP_STORAGE_DATA/flet_client.json` on device/workshop | APK/workshop `GatewayClient` |
| APK signing keystore and `FLET_ANDROID_SIGNING_*` values | Outside the repo | Manual release APK/AAB builds |
| TLS certificate/private key and tunnel credentials (DNS, Cloudflare/ngrok/Tailscale/etc.) | Reverse proxy / tunnel provider | External HTTPS termination |
| GitHub account/CLI auth | Local keyring / browser session | Maintainer actions, `gh`, CI trigger |

## Procedures

### Telegram bot token (`TELEGRAM_BOT_TOKEN`)

1. In Telegram, talk to `@BotFather`: `/revoke` or `/token` to invalidate the
   old token and obtain a new one.
2. Update `TELEGRAM_BOT_TOKEN` in `.env`.
3. Restart only `bot.py` (`/update` or `launcher.bat` restart path); the API and
   OpenCode engine stay running.
4. Confirm the bot responds (`/start`/`/status`) and the old token is rejected
   by the Telegram API. If the token leak may also have exposed chat tokens,
   rotate those too.

### OpenCode password (`OPENCODE_PASSWORD`)

1. Generate a strong random password and update `OPENCODE_PASSWORD` in `.env`
   (remove the legacy `OPENCODE_SERVER_PASSWORD` if still present).
2. If `api_main.py` launched its own `opencode serve`, stop and restart
   `api_main.py` so it adopts/starts the server with the new password. If you
   run an external OpenCode server, change its password first, then restart
   `api_main.py`; keep the server bound to loopback (`OPENCODE_SERVER_HOST`);
   only use `OPENCODE_SERVER_ALLOW_REMOTE=1` with TLS and firewall rules.
3. Confirm `GET /api/info` with the new Basic auth (`opencode:<new>`) succeeds
   and old credentials receive `401`; check `/v1/health` and a prompt flow.
4. Never log the password; existing logging redacts credentials.

### OpenAI API key (`OPENAI_API_KEY`)

1. Revoke the old key in the OpenAI dashboard and create a replacement.
2. Update `.env`; restart the processes that use transcription (`bot.py`, and
   `api_main.py` if transcription is invoked through the API).
3. Verify transcription works only if the feature is enabled; otherwise keep
   the key unset.

### Per-chat Telegram tokens (`data/telegram_tokens.json`)

With `api_main.py` running on loopback:

```powershell
# Revoke by client_id (also removes matching local entry when revoked=true)
.\.venv\Scripts\python.exe scripts\provision_chat_token.py revoke <client_id>
# Issue a replacement (prints the secret once; persists it atomically)
.\.venv\Scripts\python.exe scripts\provision_chat_token.py issue <chat_id>
```

Restart `bot.py` after provisioning/revocation so it reloads
`data/telegram_tokens.json`. If you need to rotate tokens for a chat without
revoking by id first, find the matching `client_id` from the `issue` output
history or the local store/DB before deleting entries; never print the full
token. For a suspected server compromise, revoke all chat clients and issue
fresh ones, then rotate `TELEGRAM_BOT_TOKEN` as well.

### Device/API tokens (`data/api_tokens.db` and APK/workshop storage)

- Revoke a device from loopback: `POST /v1/pairing/revoke` with
  `{"client_id": "<id>"}` (see [docs/api/pairing.md](../api/pairing.md)); the
  next call with that token receives `401`.
- On the device, use **Ajustes** to disconnect/re-pair (APK) or delete
  `flet_client.json`/`flet_client_config.json` from `FLET_APP_STORAGE_DATA` for a
  clean onboarding; the workshop uses `data/flet_client.json`.
- For a lost/stolen device, revoke its `client_id` first; do not rely on file
  deletion alone. Rotate `OPENCODE_PASSWORD` and any `.env` secrets if the host
  may also be compromised.

### APK signing material

1. Keep keystores and `FLET_ANDROID_SIGNING_*` values outside the repo and in
   encrypted offline storage.
2. If a keystore is lost, you cannot sign updates accepted by existing installs
   under the same package; plan a new signing identity/application id and a
   migration announcement.
3. If compromised, rotate to a new keystore, update the release checklist, and
   publish a clean build; old artifacts signed with the compromised key remain
   untrusted.

### TLS / tunnel credentials

Rotate certificates/keys at the reverse proxy or tunnel provider, update the
proxy configuration (never commit private keys), reload the proxy, verify
`https://<host>/v1/health`, and revoke old tunnel tokens/API keys. Keep the API
bound to `127.0.0.1` and never publish the OpenCode engine port.

### GitHub / maintainer credentials

Revoke old personal access tokens / SSH keys, re-run `gh auth login`, review
active sessions and authorized apps, and enable 2FA. Repository workflows use
short-lived `GITHUB_TOKEN` with `contents: read` (plus `security-events: write`
only for CodeQL); no long-lived repository secrets are required by the current
workflows. If secrets are added later, store them in GitHub Actions secrets and
rotate there.

## Verification and cleanup

- Confirm old credentials fail (`401`/provider rejection) and new ones work.
- Check `bot.log*` and `git status` to ensure no secret was written or staged;
  if a secret was committed, rotate first, then purge history with maintainer
  approval.
- Delete old `.env` backups and temporary exports securely; update the backup
  vault and any password manager entries.
- Record rotations in your private operations log (date, secret name, reason),
  never the secret value.
