# Security Policy

## Supported versions

This is a personal project maintained on a best-effort basis. Security fixes
are applied to `main` and the latest `0.1.x` line.

| Version | Supported |
| --- | --- |
| `0.1.x` (`main`) | Yes |
| Older versions / forks | No |

## Reporting a vulnerability

Please **do not open a public issue** for a suspected vulnerability.

Report it privately through GitHub's private vulnerability reporting:

<https://github.com/JosedeJesusAndrade/Sdd-Orchestrator-Bot/security/advisories/new>

Include as much detail as you can:

- affected version, commit, or branch;
- a description of the issue and its security impact;
- reproduction steps or a proof of concept (use placeholder values, never real
  secrets or live tokens);
- relevant configuration (OS, Python version, deployment mode: API-only,
  Telegram fallback, APK, reverse proxy);
- any suggested mitigation.

You should receive an acknowledgement within 7 days. This is a single-maintainer
project, so timelines are best-effort; fixes and coordinated disclosure are
targeted within 90 days of confirmation, or sooner when practical. Credit is
given on request.

## Scope

In scope:

- source code in this repository (`api/`, `services/`, `gateway/`, `flet_app/`,
  `frontends/telegram/`, `handlers/`, `persistence/`, `scripts/`);
- authentication, pairing, and token handling (`api/`, `scripts/provision_chat_token.py`);
- CI workflows and repository configuration;
- Android APK build/security configuration in `pyproject.toml` and
  `docs/flet-apk.md`.

Out of scope:

- your own deployment misconfiguration (for example exposing the API directly
  to the Internet without TLS, publishing `/metrics`, or weak local file
  permissions);
- leaked operator secrets or API keys; rotate them immediately and do not send
  them in a report;
- vulnerabilities in third-party dependencies (report them upstream; you may
  also notify us through the same private channel);
- social engineering or denial of service against someone else's instance.

Hardening guidance lives in [docs/operations/threat-model.md](docs/operations/threat-model.md),
[docs/api/tls-reverse-proxy.md](docs/api/tls-reverse-proxy.md), and
[docs/flet-apk.md](docs/flet-apk.md). This policy does not authorize testing
against systems you do not own or have permission to test.
