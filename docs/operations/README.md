# Operations Runbooks

Operational guidance for running Sdd-Orchestrator-Bot on a single host. Commands
assume the repository root, PowerShell on Windows, and a virtual environment at
`.venv` (use `.venv/bin/python` on POSIX). Scripts read the root `.env`; never
commit secrets or runtime state.

- [backup-restore.md](backup-restore.md) — what to back up (`sessions.json`,
  token store, API state DB), consistent snapshots, restore, and validation.
- [secret-rotation.md](secret-rotation.md) — rotating the Telegram bot token,
  OpenCode password, OpenAI key, chat/device tokens, signing material, and TLS
  credentials.
- [incident-response.md](incident-response.md) — containment, evidence
  preservation, recovery, and follow-up for lost tokens, exposure, or host
  compromise.
- [threat-model.md](threat-model.md) — assets, trust boundaries, controls, and
  known residual risks/limitations.
- [release.md](release.md) — versioning, changelog, tagging, manual APK build,
  and GitHub Release checklist.

Related references:

- [docs/api/tls-reverse-proxy.md](../api/tls-reverse-proxy.md)
- [docs/api/pairing.md](../api/pairing.md)
- [docs/flet-apk.md](../flet-apk.md)
- [docs/governance.md](../governance.md)
- [SECURITY.md](../../SECURITY.md)
