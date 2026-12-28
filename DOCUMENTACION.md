# Sdd-Orchestrator-Bot — Documentación técnica

Documentación del estado real del repositorio en `main`.
Está dirigida a quien necesita mantener, extender o desplegar el bot.

> **Nombre del proyecto.** El directorio local, el remoto de GitHub
> (`JosedeJesusAndrade/Sdd-Orchestrator-Telegram-Bot`) y la clave de proyecto de
> Engram conservan el nombre histórico. El [ADR 0001](docs/adr/0001-frontend-agnostic-core.md)
> documenta el rename previsto a `Sdd-Orchestrator-Bot`: el código ya es un core
> frontend-agnóstico y Telegram es solo uno de sus frontends.

---

## Tabla de contenidos

1. [Introducción](#1-introducción)
2. [Arquitectura](#2-arquitectura)
3. [Configuración](#3-configuración)
4. [Modelos](#4-modelos)
5. [Sesiones](#5-sesiones)
6. [Backends de OpenCode](#6-backends-de-opencode)
7. [Comandos](#7-comandos)
8. [Permisos](#8-permisos)
9. [Taller dev (Flet) y APK principal](#9-taller-dev-flet-y-apk-principal)
10. [Autenticación](#10-autenticación)
11. [Logging](#11-logging)
12. [Tests](#12-tests)
13. [CI/CD y despliegue](#13-cicd-y-despliegue)
14. [Seguridad](#14-seguridad)
15. [Troubleshooting](#15-troubleshooting)
16. [Decisiones y ADRs](#16-decisiones-y-adrs)
17. [Notas para Linux/VPS](#17-notas-para-linuxvps)
18. [Apéndice: estructura del repositorio](#18-apéndice-estructura-del-repositorio)

---

## 1. Introducción

### 1.1 Propósito

Este proyecto es un **core frontend-agnóstico** para ejecutar prompts de
desarrollo contra un agente **OpenCode**. El core se expone como **API HTTP/SSE
`/v1`** mediante un **split físico de dos procesos**: `api_main.py` es el dueño
único del core, del guard de `sessions.json` y del ciclo de vida del motor
OpenCode; todos los clientes consumen `/v1` a través de `GatewayClient`:

- **APK Android** (`flet_app/` compartido + shim raíz `main.py` + `[tool.flet]`),
  **interfaz principal y única real** del producto; cliente HTTP/SSE
  (`HttpGateway`) con onboarding/Ajustes, emparejamiento exchange-only en
  dispositivo y almacenamiento bajo `FLET_APP_STORAGE_DATA`. Build manual con
  checklist en [docs/flet-apk.md](docs/flet-apk.md).
- **Taller Flet desktop/web** (`flet_app/` compartido, dev-only, sin fork), el
  mismo cliente HTTP/SSE para iterar contra el contrato exacto del APK; se lanza
  con `run_workshop.bat` (`FLET_APP_RUNTIME=workshop`) y conserva `.env`/loopback.
- **Telegram** (`frontends/telegram/`, entry point `bot.py`), **fallback sin VPS**
  **cliente HTTP/SSE** (`HttpGateway` por chat con token fijado a
  `telegram:{chat_id}`), para operar sin APK ni servidor dedicado.

`InProcessGateway` se conserva solo para pruebas, herramientas internas y
rollback; no forma parte del camino de producción. El core vive en `services/` y
no conoce Telegram ni Flet. El agente OpenCode se consume de dos formas:

- **Servidor** (`OPENCODE_BACKEND=server`, default): proceso `opencode serve`
  por HTTP/SSE, con permisos interactivos y streaming en vivo.
- **CLI** (`OPENCODE_BACKEND=cli`): `opencode run --format json` por prompt,
  como rollback sin diálogos de permiso.

El bot **no integra MCPs por sí mismo**. Context7, Engram, Notion y cualquier
otro MCP son configuración del agente OpenCode (`opencode.json`); el bot solo
transporta prompts y respuestas.

### 1.2 Casos de uso

- Usar el **APK Android** como interfaz principal (chat, sesiones, explorador,
  permisos y Ajustes) contra la API `/v1`.
- Desarrollar y validar la UI compartida en el **taller Flet dev-only**
  (`run_workshop.bat`) contra el mismo contrato.
- Enviar prompts SDD desde Telegram (fallback sin VPS) sin abrir una terminal.
- Gestionar varias sesiones por conversación (`/session`).
- Cambiar modelo por chat (`/model`, `/config`).
- Crear Pull Requests desde Telegram (`/pr`).
- Reiniciar el bot tras un `git pull` (`/update` + `launcher.bat`).
- Enviar notas de voz y transcribirlas con OpenAI Whisper (opcional).
- Aprobar o rechazar permisos del agente desde el APK/taller o Telegram.
- Consultar el historial de conversaciones desde la UI compartida (`flet_app`).

### 1.3 Stack real

| Componente | Tecnología | Observaciones |
|---|---|---|
| Lenguaje | Python `>=3.11` | `pyproject.toml` |
| Bot (fallback) | `python-telegram-bot>=21.0` | Probado con 22.8 |
| UI compartida (APK principal + taller dev-only) | `flet==1.0.3` (extras `gui`/`workshop`) | Cliente HTTP/SSE de la API; mismo `flet_app` sin fork |
| API | `fastapi` + `uvicorn` | API HTTP/SSE `/v1` sobre el core |
| HTTP/SSE | `httpx>=0.28` | Cliente HTTP/SSE (API y servidor OpenCode) |
| Orquestador | OpenCode (`server` o `cli`) | El binario se autodetecta |
| Voz | `openai>=1.0.0` (opcional) | Whisper `whisper-1` |
| Lint | `ruff` | Reglas `E, F, I, N, W, UP, B, C4, SIM, T20` |
| Tipos | `mypy==2.3.1` | `strict = true`, con overrides para tests y librerías |
| Tests | `pytest` + `pytest-asyncio` (+ `pytest-timeout==2.4.0` en `dev`) | `asyncio_mode = "auto"` |
| CI | GitHub Actions | Tier jobs en 3.12; matriz full 3.11 y 3.13 |

---

## 2. Arquitectura

### 2.1 Tres capas y una regla de importación

| Capa | Ubicación | Responsabilidad | Puede importar |
|---|---|---|---|
| Core | `services/`, `core_config.py`, `formatting/`, `opencode/`, `persistence/` | Dominio, orquestación, persistencia y puertos | stdlib y módulos del core (`core_config`, `formatting`, `opencode`, `persistence`, `utils`) |
| Frontends | `flet_app/` (UI compartida APK + taller), `frontends/telegram/` (fallback), `handlers/`, `bot.py` | Transporte, UI, autenticación y clientes del contrato | `gateway/*`, DTOs y su propio frontend; `bot.py` no importa el core ni `api.*` |
| API | `api/`, `api_main.py` | Expone el core por HTTP/SSE (`/v1`); es dueño único del core, guard y lifecycle del motor | el core |

La regla que sostiene el diseño es verificable:

> `services/` **nunca** importa `telegram`, `flet`, `frontends/`, `handlers/`
> ni `bot.py`.

Se comprueba en `tests/test_core_isolation_boundary.py` con dos mecanismos:
importación de cada módulo del core en un subproceso (sin `telegram`/`flet` en
`sys.modules`) y escaneo estático de `services/**`.

### 2.2 Composition roots

`api_main.py` es el *composition root* del producto y el único proceso que llama
a `services.composition.build_prompt_stack()`, adquiere `SingleProcessGuard` y
posee el lifecycle del servidor OpenCode. Es también el único escritor de
`sessions.json`.

```text
APK Android (principal) ──> HttpGateway ─────┐
Taller Flet (dev-only)  ──> HttpGateway ─────┼──> API /v1 (api_main.py) ──> CoreStack
Telegram (fallback) ──> bot.py (HttpGateway) ┘      ↑ guard + core + motor (dueño único)
```

La jerarquía de clientes (APK principal / taller dev-only / Telegram fallback) y
el layout Opción 1 (`main.py` raíz + `[tool.flet]`, sin reestructurar) están en
el [ADR 0003](docs/adr/0003-apk-first-workshop-telegram.md).

`bot.py` y `flet_app/main.py` **no** son composition roots del core: son
clientes HTTP/SSE que no construyen el core ni abren `SessionStore`; el APK y el
taller comparten `flet_app` sin fork solo cambiando el runtime. El bot
resuelve cada chat con un `HttpGateway` autenticado con su token de chat y
`API_BASE_URL`; sus pumps SSE (`TelegramEventPump`) reciben turnos y permisos, un
renderer (`TelegramTurnRenderer`) actualiza los mensajes y un consumer por chat
(`TelegramPermissionConsumer`) muestra los permisos solo al chat dueño. El
servidor OpenCode consume el único `CoreStack` del proceso API.

`CoreStack` (`services/composition.py`) contiene el grafo compartido:
`SessionStore`, `AIProviderFactory`, `PromptService`, `StatusService`,
`HealthService`, `SessionService`, `SettingsService`, `WorkdirService`,
`EffectiveWorkdir`, `OpenCodeModelCatalog`, `PullRequestService`,
`TranscriptionService`, `AgentSessions`, `ConversationsService`, `start_time` y,
solo en modo servidor, el manager, el cliente HTTP, el `PermissionPort` y el
`PermissionRouter`.

`EffectiveWorkdir` es la única fuente de verdad del directorio de trabajo por
conversación: resuelve una ruta con precedencia estricta (setting del chat →
`OPENCODE_WORKDIR` → raíz del repo) y se inyecta en `PromptService`,
`ConversationsService`, `StatusService` y `SessionService`. Ningún otro módulo
del core referencia `OPENCODE_WORKDIR` ni `BASE_DIR` directamente.

`OpenCodeModelCatalog` alimenta el selector de modelo de Flet: consulta
`GET /api/provider` + `GET /api/model?types=chat` con `location[directory]`,
cae a `opencode models` (líneas planas, sin flag verbose) y, como último
recurso, a los alias de `MODEL_ALIASES`. Cachea las opciones 300 s y recomputa
`is_default` por conversación en cada lectura.

### 2.3 Puertos del core

| Puerto | Contrato | Implementación Telegram | Implementación Flet |
|---|---|---|---|
| `ChatView` + `CoreStrings` | `services/chat_view.py` | `frontends/telegram/chat_view.py` | `flet_app/flet_chat_view.py` |
| `ProgressHandle` | `services/chat_view.py` | `_TelegramProgressHandle` | `FletProgressHandle` |
| `PermissionPort` / `PermissionPresenter` | `services/permissions.py` | `frontends/telegram/permission_presenter.py` | `flet_app/flet_permission_presenter.py` |
| `AIBackend` | `services/ai_backend.py` | `opencode_server_backend.py` / `opencode_cli_backend.py` | igual |
| `FrontendGate` | `services/frontend_gate.py` | `TelegramGate` (`frontends/telegram/gate.py`) | — (la API autentica con bearer token) |
| `ConversationKey` | `services/conversation.py` | `frontends/telegram/keys.py` | `flet_app/keys.py` |
| `SessionStorePort` | `services/session_store.py` | `SessionStore` | `SessionStore` |
| `ProviderFactoryPort` | `services/ai_provider_factory.py` | `AIProviderFactory` | `AIProviderFactory` |

`PromptService` depende de `ChatView`, no de Telegram. El `ProgressHandle` es
opaco: el core no ve `message_id` ni operaciones de edición de la plataforma.

### 2.4 Flujo de un prompt

Con el backend por defecto (`server`):

1. Telegram entrega el `Update`; `@authorized` valida el chat.
2. El handler llama a `container.gateway_for(chat_id).submit(prompt, view=...)`;
   `HttpGateway` envía `POST /v1/prompts` con el bearer del chat y, de forma
   aditiva, `source_label`/`strings` de Telegram. La API resuelve la identidad
   `telegram:{chat_id}` únicamente desde el token (ignora headers de
   delegación) y delega en `PromptService.submit_active` (o `submit` si se
   indica una sesión).
3. `PromptService` verifica que no haya otro prompt en ejecución para esa
   conversación.
4. Lee modelo (`SessionStore.get_model`) y sesión activa
   (`get_active_session`).
5. Abre el placeholder de progreso vía `ApiChatView` (`ChatView.start_progress`)
   sobre el sink SSE de la conversación.
6. Crea un backend **por conversación** con `AIProviderFactory.create()`.
7. `OpenCodeServerBackend.execute()` (dentro de `api_main.py`):
   - asegura el servidor (`manager.ensure_running()`);
   - crea sesión si no hay `session_id`;
   - abre el stream SSE **antes** de enviar el prompt;
   - envía el prompt y acumula texto del asistente;
   - reenvía `permission.asked` al `PermissionRouter`/`ApiPermissionPresenter`;
   - publica progreso incremental vía `on_progress`.
8. `PromptService._deliver_response()` limpia el output
   (`formatting.markdown.clean_opencode_output` + `_assemble_response`) y lo
   entrega con `ChatView.send()`; en la API esto publica `turn.*` en el sink
   SSE.
9. Persiste el `session_id` real si era una sesión nueva y incrementa
   `prompt_count` (escritor único: proceso API).

En el proceso bot, `TelegramEventPump` consume `GET /v1/events` con cursor
`Last-Event-ID` en memoria, `TelegramTurnRenderer` edita/entrega el mensaje y
`TelegramPermissionConsumer` atiende permisos. Ante reconexión, `resync` o
reinicio del bot se reconcilian estado, historial y permisos pendientes sin
reenviar el prompt. Los frames de heartbeat SSE (`: hb N`) se propagan como
evento `heartbeat` con `event_id=0`: actualizan la señal de vida del pump y no
mueven `Last-Event-ID`; el pump de Flet también los ignora sin romper el turno.

Con `OPENCODE_BACKEND=cli`, el paso 7 usa `OpenCodeCLIBackend`: un subproceso
`opencode run --format json` y un ticker de progreso cada 5 segundos.

### 2.5 Flujo de una nota de voz

1. El handler descarga el audio y obtiene sus bytes (sin rutas locales
   compartidas).
2. `HttpGateway` envía los bytes a `POST /v1/transcriptions` con el bearer del
   chat (multipart o cuerpo crudo; límite 25 MiB).
3. La API escribe un archivo temporal con cleanup; `TranscriptionService` valida
   que esté habilitado (`OPENAI_API_KEY`).
4. `WhisperTranscriber` llama a OpenAI (`whisper-1`, `response_format="text"`).
5. Devuelve `{text}`; el bot ejecuta el texto como un prompt normal.
6. El archivo temporal se elimina siempre en `finally`.

### 2.6 Patrones y principios

| Patrón / principio | Implementación real |
|---|---|
| Dependency Injection | `AppContainer` de Telegram en `frontends/telegram/container.py`; `CoreStack` en `services/composition.py` |
| Factory | `AIProviderFactory.create()` crea una instancia **nueva** por conversación; no cachea |
| Strategy | El provider se selecciona por el setting `provider`; hoy solo existe `opencode` |
| Adapter | `TelegramAdapter` implementa `BotPort`; `TelegramChatView` implementa `ChatView` |
| Decorator | `@authorized` resuelve el gate desde `bot_data` |
| Protocol | `AIBackend`, `BotPort`, `ChatView`, `FrontendGate`, `PermissionPort` |
| Single Responsibility | Servicios de negocio en `services/`; handlers delgados en `handlers/` |

### 2.7 Componentes principales

| Componente | Rol | Ubicación |
|---|---|---|
| `bot.py` | Entry point y composition root de Telegram: cliente HTTP/SSE puro (PTB, `HttpGateway` por chat, pumps SSE, renderer, permisos) | raíz |
| `api_main.py` | Entry point de la API HTTP/SSE (`/v1`); dueño único de core, guard y lifecycle del motor OpenCode | raíz |
| `main.py` (raíz) | Entry shim del APK: delega en `flet_app.main` y ejecuta `ft.run(main)` | raíz |
| `flet_app/main.py` | Entry de la UI compartida (APK principal + taller dev-only), cliente HTTP/SSE de la API | `flet_app/` |
| `build_prompt_stack()` | Composition root del core (solo lo llama `api_main.py`) | `services/composition.py` |
| `HttpGateway` | Cliente HTTP/SSE de `/v1` (Flet y Telegram en producción) | `gateway/http.py` |
| `InProcessGateway` | Adaptador interno/tests/rollback; no se usa en producción | `gateway/in_process.py` |
| `TelegramEventPump` | Pump SSE por chat con `Last-Event-ID`, backoff y `resync` | `frontends/telegram/event_pump.py` |
| `TelegramTurnRenderer` | Render de `turn.*` por edición/entrega con copy de Telegram | `frontends/telegram/turn_renderer.py` |
| `TelegramPermissionConsumer` | Consumo de `permission.asked/resolved` por chat (sin broadcast) | `frontends/telegram/permission_presenter.py` |
| `ChatTokenStore` | Persistencia local de tokens por chat (`data/telegram_tokens.json`) | `frontends/telegram/token_store.py` |
| `scripts/provision_chat_token.py` | CLI loopback para provisionar/revocar tokens por chat | `scripts/` |
| `AppContainer` | Payload DI de Telegram (gateways/pipelines por chat, gate, container) | `frontends/telegram/container.py` |
| `PromptService` | Orquestación de prompts, cancelación, entrega | `services/prompt_service.py` |
| `SessionStore` | Estado de sesiones, settings, migración | `services/session_store.py` |
| `OpenCodeServerBackend` | Transporte HTTP/SSE con permisos y streaming | `services/opencode_server_backend.py` |
| `OpenCodeCLIBackend` | Rollback por subproceso | `services/opencode_cli_backend.py` |
| `PermissionRouter` | Rendezvous de decisiones entre backend y UIs | `services/permission_router.py` |
| `EffectiveWorkdir` | Resuelve el workdir efectivo por conversación | `services/effective_workdir.py` |
| `OpenCodeModelCatalog` | Catálogo de modelos para el selector | `services/model_catalog.py` |
| `AgentSessions` | Historial de sesiones (SQLite directo, CLI de respaldo) | `services/agent_sessions.py`, `opencode/` |
| `MessageSender` | MarkdownV2, fallback y troceo de Telegram | `frontends/telegram/message_sender.py` |
| `formatting/markdown.py` | Limpieza neutral de output (sin I/O) | `formatting/` |
| `flet_app/data/` | Controladores headless (sin widgets) de la UI compartida | `flet_app/data/` |
| `handlers/` | Adaptadores delgados de comandos y mensajes | `handlers/` |

La capa `flet_app/data/` concentra la lógica de la UI compartida sin importar `flet`:
`SidebarController`, `SessionSwitcher`, `ExplorerController`,
`ModelSelectorController` y `StatusStripController`. Cada controlador consume el
`GatewayClient` (vía los adaptadores de `flet_app/data/gateway_sources.py`) y
publica un snapshot tipado; las vistas (`screens/`, `components/`) solo pintan
datos y emiten callbacks. `tests/test_flet_data_boundary.py` impone que esa capa
no importe widgets.

### 2.8 Formateo y troceo del output

- **Neutral** (`formatting/markdown.py`): `clean_opencode_output()` quita
  ANSI, headers `> agente · modelo`, tool traces (incluida la variante cp1252
  descrita por sus code points, sin incrustar bytes corruptos), líneas de
  auto-rechazo y líneas vacías repetidas. `_filter_stderr()` y
  `_assemble_response()` combinan stdout/stderr.
- **Telegram** (`frontends/telegram/formatting.py`): `split_message(text, max_len)`
  parte el texto; `max_len` es obligatorio y lo inyecta el frontend (4000,
  `TELEGRAM_MAX_MESSAGE_LENGTH`).
- `MessageSender.send_formatted()` intenta MarkdownV2 y, si falla, reintenta en
  texto plano sin `*`, `` ` ``, `#` ni `_`.

---

## 3. Configuración

### 3.1 Dos mitades, sin `SystemExit` en import

La configuración está partida en dos módulos:

- **`core_config.py`**: paths, logging, OpenCode, OpenAI, modelos y sesiones.
  Importarlo **no** falla y **no** configura logging.
- **`telegram_config.py`**: token y `ALLOWED_CHAT_IDS`. `load_telegram_config()`
  valida la allow-list de forma explícita y falla con `SystemExit(1)` si está
  vacía o no es numérica. Se llama desde `bot.py` antes de construir la app.

`python -c "import services.composition"` funciona sin variables de Telegram.
El detalle está en [ADR 0001](docs/adr/0001-frontend-agnostic-core.md).

### 3.2 Variables de entorno

La plantilla comentada es `.env.example`.

| Variable | Obligatoria | Default | Descripción |
|---|---|---|---|
| `TELEGRAM_BOT_TOKEN` | Sí en la práctica | `""` | Token de @BotFather. `load_telegram_config()` no lo valida; PTB falla al construir la app si es inválido. |
| `ALLOWED_CHAT_IDS` | Sí | `""` | CSV de enteros. Una lista vacía o no numérica es fatal. |
| `OPENCODE_BACKEND` | No | `server` | `server` o `cli`. Cualquier otro valor falla en `build_prompt_stack()`. |
| `OPENCODE_WORKDIR` | No | raíz del repo (`BASE_DIR`) | Workdir por defecto; cada chat puede sobreescribirlo. |
| `OPENCODE_TIMEOUT` | No | `300` | Timeout del prompt en segundos. En modo servidor es un deadline **idle**. |
| `OPENCODE_CMD` | No | autodetección | Ruta al binario de OpenCode (`PATH`, `opencode.cmd`, npm en Windows). |
| `OPENCODE_PERMISSION_TIMEOUT` | No | `0` | `0` = esperar al humano sin límite; `>0` = auto-rechazar tras N segundos. |
| `OPENCODE_SERVER_HOST` | No | `127.0.0.1` | Solo loopback (`127.0.0.1`, `::1`, `localhost`) salvo opt-in. |
| `OPENCODE_SERVER_PORT` | No | `4096` | Puerto del servidor. |
| `OPENCODE_PASSWORD` | Sí en modo `server` | `""` | Basic auth v2 (usuario `opencode`). Vacío = fallo al arrancar. |
| `OPENCODE_SERVER_PASSWORD` | No (heredada) | `""` | Fallback de `OPENCODE_PASSWORD` solo si la preferida está vacía/ausente. |
| `OPENCODE_SERVER_BINARY` | No | `OPENCODE_CMD` | Binario para `opencode serve`. |
| `OPENCODE_SERVER_ALLOW_REMOTE` | No | deshabilitado | `1`/`true`/`yes` permite un host no loopback. |
| `OPENAI_API_KEY` | No | `""` | Habilita transcripción de voz. |
| `BOT_LOG_FORMAT` | No | `text` | `text` (key=value) o `json`. Un valor inválido cae a `text` con warning. |
| `BOT_LOG_FILE` | No | `<repo>/bot.log` | Archivo de log rotativo (5 MB, 3 backups). |
| `EXPLORE_DB` | No | deshabilitado | `1`/`true`/`yes` explora el esquema de `opencode.db` al arrancar. |
| `OPENCODE_DB_PATH` | No | `$XDG_DATA_HOME/opencode/opencode.db` o `~/.local/share/opencode/opencode.db` | SQLite usado por las lecturas directas de historial (tests e instalaciones a medida). |
| `API_MAX_CONCURRENT_TURNS` | No | `3` | Límite **GLOBAL del proceso** (compartido por todos los clientes del proceso: Telegram y los clientes de la API, Flet incluido) de turnos simultáneos entre sesiones **distintas** en modo `server`. Rango válido `1-8`; inválido cae a `3` con warning. `cli` siempre es serial (`1`). |
| `API_PER_CLIENT_MAX_CONCURRENT_TURNS` | No | deshabilitado | Sub-cap **opcional** por cliente (rango `1-8`). Apagado por defecto; si se define, limita a un cliente sin reducir el techo global y rechaza con `concurrency_limit`. |
| `API_ENGINE_CAPACITY_PATH` | No | `data/engine_capacity.json` | Veredicto del arnés de capacidad del motor; si existe, **capa** el límite. Falta o SKIP = límite intacto. |
| `API_ENABLED` | No | deshabilitado | Flag de **readiness**: `api_main.py` siempre sirve `/v1`; el valor se reporta en `GET /v1/ready.api_enabled` (y condiciona el veredicto `ready`). |
| `API_HOST` / `API_PORT` | No | `127.0.0.1` / `8000` | Bind de la API (loopback por defecto). |
| `API_BASE_URL` | No | `http://{API_HOST}:{API_PORT}` | URL base que usan los clientes HTTP (bot y Flet) y el CLI de provisión de tokens. |
| `API_CORS_ORIGINS` | No | ninguno | Orígenes CORS permitidos (solo fallback de navegador). |
| `API_PAIRING_TTL` | No | `300` | Vida del código de pairing en segundos. |
| `API_TOKENS_PATH` | No | `data/api_tokens.db` | SQLite de tokens de dispositivo (solo `sha256`). |
| `API_LOCK_PATH` | No | `sessions.json.lock` | Lockfile del proceso único; solo `api_main.py` lo adquiere. |

Notas:

- `OPENCODE_TIMEOUT` y `OPENCODE_PERMISSION_TIMEOUT` se convierten con `int()`;
  un valor no numérico falla al importar `core_config`.
- El servidor escucha solo en loopback porque el proceso que construye el core
  (`api_main.py`) es local; el bot ya no consulta el engine. Un host distinto
  lanza `OpenCodeServerConfigError` salvo `OPENCODE_SERVER_ALLOW_REMOTE=1`.
- `OPENCODE_PASSWORD` (y el fallback heredado `OPENCODE_SERVER_PASSWORD`) nunca se escribe en los logs.

### 3.3 Allow-list de chat IDs

El bot solo responde a chats incluidos en `ALLOWED_CHAT_IDS`. Los mensajes de
otros chats se ignoran silenciosamente (se registra `event=unauthorized`).

Para agregar un chat:

1. Habla con el bot desde el chat deseado.
2. Ejecuta `python scripts/get_chat_id.py` y envía `/start`.
3. Agrega el ID a `ALLOWED_CHAT_IDS`.
4. Con la API corriendo, provisiona el token del chat:
   `python scripts/provision_chat_token.py issue <chat_id>`.
5. Reinicia el bot (la identidad `telegram:{chat_id}` queda fijada por el token).

`scripts/get_chat_id.py` carga `TELEGRAM_BOT_TOKEN` desde
`Path(__file__).resolve().parent.parent / ".env"`, es decir, la **raíz** del
repositorio (el mismo `.env` que usa el bot). Crea ahí tu `.env` o exporta la
variable en el entorno antes de ejecutarlo.

### 3.4 Configuración por chat

`/config` lee y escribe settings por conversación. Las claves válidas son:

| Clave | Validación | Persistencia |
|---|---|---|
| `model` | `resolve_model()` (alias o `provider/model`) | clave superior `model` |
| `timeout` | entero en `(0, 86400]` | `settings.timeout` |
| `workdir` | ruta tal cual | `settings.workdir` |
| `provider` | string libre; si no está registrado, el prompt falla al crear el backend | `settings.provider` |

Los settings se guardan en `sessions.json` bajo la clave `settings` de cada
conversación. **Importante:** el modelo que usa la ejecución se lee con
`SessionStore.get_model()` desde la clave **superior** `model`; `/config model`
escribe en esa misma clave superior (igual que `/model`) y **sí** cambia el
modelo efectivo del prompt. `/config` y `/model` comparten el mismo valor.

### 3.5 Tokens por chat (Telegram)

- `POST /v1/admin/chat-tokens` con `{"chat_id": N}` (solo loopback) crea un
  token hash-only con identidad fijada `telegram:N` y devuelve
  `{token, client_id, identity}` una sola vez.
- `DELETE /v1/admin/chat-tokens/{client_id}` (solo loopback) revoca; la
  siguiente petición con ese token recibe `401`.
- CLI: `scripts/provision_chat_token.py issue <chat_id>` y
  `scripts/provision_chat_token.py revoke <client_id>`. Usa `API_BASE_URL` o el
  bind loopback (`API_HOST`/`API_PORT`) y carga el `.env` del repo igual que el
  bot/API. `issue` persiste automáticamente `{token, client_id, identity}` en el
  store del bot vía `ChatTokenStore` además de imprimir el JSON una sola vez;
  `--no-persist`/`--print-only` omite el guardado y `--tokens-path` cambia el
  archivo. `revoke` elimina la entrada local cuyo `client_id` coincide cuando la
  API reporta `revoked=true`. Reinicia el bot tras provisionar para recargar los
  tokens.
- El bot guarda los tokens por chat en `data/telegram_tokens.json`
  (`ChatTokenStore`, escritura atómica tmp→replace). En POSIX el archivo se
  restringe a `0600`; en Windows `chmod` solo alterna el atributo de solo
  lectura y no programa ACL, así que el endurecimiento es best-effort y el
  acceso depende de los ACL del sistema de archivos (por ejemplo, el perfil del
  usuario). Ese archivo no se commitea.
- La identidad se deriva únicamente del bearer token (`telegram:{chat_id}`); los
  headers `X-Conversation-Key`/`X-Telegram-Chat-Id` se ignoran. Los tokens de
  pairing de Flet/APK conservan la identidad `api:{client_id}`.

---

## 4. Modelos

### 4.1 Alias reales

`core_config.MODEL_ALIASES` define exactamente:

| Alias | Modelo resuelto |
|---|---|
| `pro` | `deepseek/deepseek-v4-pro` |
| `flash` | `deepseek/deepseek-flash` |
| `deepseek-v4-pro` | `deepseek/deepseek-v4-pro` |
| `deepseek-flash` | `deepseek/deepseek-flash` |
| `m3` | `minimax/MiniMax-M3` |
| `minimax-m3` | `minimax/MiniMax-M3` |

`DEFAULT_MODEL` es `deepseek/deepseek-flash`. `resolve_model()` devuelve el
valor tal cual si no coincide con ningún alias, y el backend lo pasa al agente
con formato `provider/model`.

### 4.2 Agregar un modelo

Si el agente OpenCode ya soporta el modelo, no hace falta código: usa
`/model provider/model` o agrega un alias en `core_config.MODEL_ALIASES`.

### 4.3 Agregar un provider

1. Implementa el protocolo `AIBackend` (`services/ai_backend.py`), incluido el
   atributo `supports_live_progress` y el parámetro `on_progress` de
   `execute()`.
2. Regístralo en `AIProviderFactory.register(nombre, clase, **kwargs)`.
3. Ajusta `services/composition.py` para registrar el provider.
4. Selecciónalo con el setting `provider` (hoy `/config provider`).

`AIProviderFactory.create()` siempre construye una instancia nueva; no hay
singletons compartidos entre conversaciones.

### 4.4 Catálogo de modelos del selector

El selector de Flet no usa la lista estática de alias: `OpenCodeModelCatalog`
lee la lista **real** de proveedores y modelos del agente. Orden de fuentes:

1. `GET /api/provider` + `GET /api/model?types=chat` con
   `location[directory]` (rápido y completo); conserva solo proveedores no
   deshabilitados y modelos con `enabled is True`, `status == "active"`,
   `type == "chat"`, `capabilities.output` (arreglo) con `"text"` y orden del
   servidor. Los modelos beta habilitados se ocultan a propósito (nota de UX).
2. `opencode models` fuera del event loop (respaldo con líneas planas
   `provider/model`; el flag verbose se eliminó en v2).
3. Los ids canónicos de `MODEL_ALIASES`.
4. Snapshot vacío.

Las opciones se cachean 300 s y las lecturas concurrentes comparten una sola
petición mediante un `asyncio.Lock`. `is_default` se recalcula por conversación
en cada `list()`.

---

## 5. Sesiones

### 5.1 Concepto

Cada conversación mantiene sesiones nombradas. La clave depende del cliente:
`telegram:{chat_id}` en Telegram (fijada por su token de chat) y
`api:{client_id}` en clientes API/Flet autenticados con token de pairing;
`flet:local` es solo una clave local legada. La identidad se deriva únicamente
del bearer token; los headers de delegación se ignoran. Una sola sesión está
activa. Una sesión puede existir sin ID real de OpenCode (`id: null`): se
materializa en el próximo prompt.

### 5.2 `SessionStore` — internals

`services/session_store.py` es la única fuente de verdad del estado de
sesiones. Usa:

- `asyncio.Lock` para serializar el acceso concurrente;
- caché TTL de 2 segundos para evitar lecturas de disco por handler;
- escritura atómica (`sessions.json.tmp` → `replace`);
- migración idempotente de claves legadas;
- backup `sessions.json.bak` antes de la primera reescritura por migración;
- copia de un JSON corrupto a `sessions.json.corrupt-<timestamp>` y arranque
  limpio.

API principal:

```python
get_active_session(conversation_id) -> SessionInfo | None
create_session(conversation_id, name) -> SessionInfo
switch_session(conversation_id, name) -> SessionInfo
delete_session(conversation_id, name) -> str | None
list_sessions(conversation_id) -> list[SessionInfo]
get_model / set_model
increment_prompt_count(conversation_id) -> int
update_session_id / update_session_title
get_chat_setting / set_chat_setting / get_all_chat_settings
reset_session(conversation_id)
```

### 5.3 Formato de `sessions.json`

```json
{
  "telegram:8664220427": {
    "active": "bot_telegram",
    "model": "deepseek/deepseek-flash",
    "settings": {
      "timeout": 900,
      "workdir": "C:/proyectos/mi-repo",
      "provider": "opencode"
    },
    "sessions": {
      "bot_telegram": {
        "id": "ses_20477ac36ffec2aYyBiD359Zfp",
        "title": "OpenCode remoto con bot de Telegram",
        "created": "2026-05-14T06:39:51+00:00",
        "last_used": "2026-05-14T16:16:07+00:00",
        "prompt_count": 11
      }
    }
  }
}
```

Las claves de conversación siguen el formato de §5.1: `telegram:{chat_id}` para
Telegram, `api:{client_id}` para clientes API/Flet autenticados con bearer token,
y `flet:local` únicamente como clave local/legada. El ejemplo de arriba usa una
conversación de Telegram.

| Campo | Descripción |
|---|---|
| `active` | Nombre de la sesión activa |
| `model` | Modelo efectivo de la conversación (lo usa `PromptService`) |
| `settings` | Settings por chat de `/config` y `/wdir` (`timeout`, `workdir`, `provider`); `model` vive en la clave superior |
| `id` | ID real de OpenCode (`ses_...`) o `null` |
| `title` | Título legible |
| `created` / `last_used` | ISO 8601 UTC |
| `prompt_count` | Prompts ejecutados |

### 5.4 Captura del ID real

El bot no inventa IDs y **no** consulta `opencode session list` al terminar:

- **Server (v2):** crea la sesión con `POST /api/session` (`title`,
  `location.directory`, `agent`, `model`, `id` opcional) y recibe `data.id`
  explícito; las sesiones existentes configuran modelo/agente con
  `POST /api/session/{id}/model` y `/agent` solo si difieren.
- **CLI:** `opencode run --format json` emite NDJSON con `sessionID` (eventos
  `text` y error de nivel superior); si el parseo falla, se recupera con la
  regex `ses_...` del stdout. `--continue --session <id>` continúa la sesión o
  la crea si no existe.

`PromptService._persist_session_id()` guarda el ID solo si la sesión activa aún
no tenía uno.

### 5.5 Discovery y adopción

- `/session discover`: lista sesiones de OpenCode con su estado de adopción
  (máximo 15 filas en la vista de Telegram).
- `/session adopt <id> <nombre>`: valida el ID contra el catálogo exacto
  (`OpenCodeSessions.get_session` sobre la DB), crea la sesión local y guarda
  el ID. El nombre debe cumplir `^[a-zA-Z0-9_-]{1,30}$`.
- `/session list`: mezcla sesiones del bot y sesiones de OpenCode no adoptadas.

### 5.6 Continuidad

`PromptService` lee la sesión activa. Si tiene `real_id`, continúa con
`--continue --session <id>` (CLI) o usa ese `session_id` (server). Si no lo
tiene, inicia una sesión nueva. **No existe expiración por inactividad**: no hay
TTL de 30 minutos ni lógica equivalente.

### 5.7 `/new`

`SessionStore.reset_session()` limpia el `id`, reinicia `prompt_count` y
conserva el nombre y el modelo. El próximo prompt crea una sesión nueva en
OpenCode.

### 5.8 Borrado

`SessionService.delete()` borra la sesión local y, si tenía `real_id`, ejecuta
`opencode session delete <id>` con timeout de
`INTERNAL_SUBPROCESS_TIMEOUT` (10 s). Si era la activa, cambia a la siguiente; si
no quedan, crea `default`.

### 5.9 Lectura de historial (SQLite directo)

`AgentSessions` responde el historial de la GUI y de Telegram. Todas las
lecturas van directo a SQLite en solo lectura (`mode=ro`): `query_opencode_db`
(`opencode/client.py`) delega en `read_sql_sync` (`opencode/db.py`), que abre
una conexión de corta vida al mismo `opencode.db` del agente y responde en
milisegundos. Nunca se invoca la CLI de base de datos (eliminada en v2). En v2
se leen `session_v2`/`session_message`/`session_part` con unión de filas
solo-legacy y dedupe donde gana v2; el historial normaliza solo texto visible
de usuario/asistente. Todo `real_id` se valida con `is_valid_real_id` y cada
literal se escapa con la regla `''` antes de interpolar el SQL.

La capa de persistencia (`persistence/sessions.py`) mantiene además una caché TTL
para `fetch_opencode_sessions()` (que ejecuta `opencode session list --format
json` y mapea `updated`/`created` de ms a la vista existente, con fallback al
formato legado) y evita reejecutar el subproceso en cada handler;
`invalidate_opencode_sessions_cache()` se llama desde `SessionService` tras cada
operación que muta sesiones.

---

## 6. Backends de OpenCode

### 6.1 Selección

`OPENCODE_BACKEND` decide el transporte en `build_prompt_stack()`:

- `server` (default): registra `OpenCodeServerBackend`.
- `cli`: registra `OpenCodeCLIBackend`.

Cualquier otro valor lanza `ValueError` al construir el core.

### 6.2 Modo servidor (default)

`OpenCodeServerBackend` habla con `opencode serve`:

- `OpenCodeServerManager.ensure_running()` adopta un servidor sano o lanza uno
  y espera `GET /api/info` autenticado (JSON v2, `version >= 2`).
- Basic auth con usuario `opencode` y `OPENCODE_PASSWORD` (fallback heredado
  `OPENCODE_SERVER_PASSWORD`).
- Loopback obligatorio salvo `OPENCODE_SERVER_ALLOW_REMOTE`.
- Solo se habla con `/api/*` (v2): las rutas de sesión van por id y los
  endpoints con ubicación (`/api/provider`, `/api/model`,
  `/api/permission/request`) llevan el deepObject
  `location[directory]=<ruta absoluta>`. El SSE global `GET /api/event` se
  filtra por el id de sesión del evento.
- Antes de cada prompt, las sesiones existentes configuran modelo/agente en la
  sesión (`/model`, `/agent`) solo si difieren; el prompt es
  `POST /api/session/{id}/prompt` con cuerpo `{text}`.
- El stream SSE se abre **antes** de enviar el prompt para no perder un
  `permission.asked`; los eventos v2 (`session.text.*`, `session.execution.*`,
  `session.idle`, `permission.asked/replied`) se normalizan y solo el texto
  visible llega a la UI.
- El texto del asistente llega en deltas y se reenvía a `on_progress`
  (throttled, solo la cola).
- El timeout es un deadline **idle**: se reinicia con cada evento. Esperar a un
  humano no consume el presupuesto del prompt.
- `permission.asked` se delega al `PermissionRouter`. Sin presenter, el router
  rechaza (fail closed).
- El supervisor del manager revisa la salud cada 30 s y reinicia tras 3 fallos
  consecutivos.
- El proceso API (`api_main.py`) es el único dueño del manager: adopta un
  `opencode serve` sano o lanza uno; `stop()` solo mata el proceso que el
  manager lanzó (ownership). El bot no toca el engine.

### 6.3 Modo CLI (rollback)

`OpenCodeCLIBackend` ejecuta:

```text
opencode run --format json [--model <model>] [--agent <agent>] \
  [--continue --session <id>] "<prompt>"
```

- Usa `asyncio.create_subprocess_exec` con `NO_COLOR=1`.
- Parsea NDJSON v2 (`type == "text"` → `part.text`; error de nivel superior
  `type == "error"` con `error.message`; `sessionID` → continuidad); ignora
  `reasoning`/`tool_use`/`step_*`.
- `--session <id>` significa continuar-o-crear-si-falta en v2; si el formato
  cambia, devuelve el stdout crudo y recupera el ID con regex.
- Timeout por `asyncio.wait_for`; al expirar mata el proceso
  (`taskkill /F /T` en Windows, `terminate()` en POSIX).
- No ofrece permisos interactivos: el agente los auto-rechaza en modo no
  interactivo. Es una limitación documentada; no se usa `--auto` ni
  `--thinking`.
- El progreso es un ticker de tiempo (5 s), no streaming real.

### 6.4 Lifecycle del servidor

`services/server_lifecycle.py`, orquestado por `api_main.py`:

1. `api_main.py` adquiere `SingleProcessGuard` sobre `sessions.json`; si otro
   proceso ya lo posee, falla explícitamente con exit 1 sin construir un segundo
   store.
2. Construye el core (`build_prompt_stack()`), ejecuta
   `start_server_lifecycle(core.server_manager, start_polling=noop)`
   (`ensure_running()` + supervisor) y después `run_api(core, settings)`.
3. Un fallo de configuración o de arranque (`OpenCodeServerError`) se registra
   con `log_startup_failure` y termina con `SystemExit(1)`, sin traceback crudo.
4. En el apagado: `stop_server_lifecycle` cancela el supervisor y llama a
   `manager.stop()`; el `finally` libera el guard.

`warm_up_server()` es un warm-up opcional que nunca lanza: devuelve `False` ante
un fallo de arranque para que el llamador muestre un aviso y reintente.

### 6.5 Concurrencia entre sesiones (modo server)

El motor acepta turnos realmente paralelos entre sesiones **distintas**, sin cola
ni backlog, bajo una sola política GLOBAL:

- **Pipeline único:** todos los clientes (Telegram, Flet y futuros clientes)
  entran por `/v1` y `PromptService.submit` (Telegram/APK mediante
  `submit_active` cuando omiten sesión, que resuelve la activa y delega). No hay
  atajo por `execute`; todos heredan reconcile + guard. El techo es process-wide
  del proceso API, no por frontend.
- **Límite GLOBAL:** `API_MAX_CONCURRENT_TURNS` (default `3`, rango `1-8`) es el
  techo **process-wide**, compartido por todos los clientes y frontends, no por
  conversación. La **misma** sesión sigue admitiendo un solo turno. Con `cli` el
  límite efectivo es `1`. El límite efectivo es
  `min(configured, engine.supported_turns)`.
- **Sub-cap por-cliente (opcional):** `API_PER_CLIENT_MAX_CONCURRENT_TURNS`
  (apagado por defecto) limita a un solo cliente sin reducir el techo global.
- **Rechazo puro:** al exceder el límite o reenviar a la misma sesión, la API
  responde `409 busy` con `reason` (`concurrency_limit` o `session_busy`) y
  `Retry-After`; el turno rechazado **nunca** se ejecuta.
- **Workdir compartido:** si dos sesiones activas comparten el workdir resuelto,
  la UI muestra un banner claro la primera vez y un indicador discreto después.
  El aviso **no** bloquea ni serializa; solo documenta que los agentes pueden
  modificar los mismos archivos.
- **Badge CLI:** con `backend="cli"` la UI muestra "Modo CLI · turnos en serie"
  con tooltip; `/v1/status` expone `backend`, `parallel` y
  `max_concurrent_turns`.
- **Degradación del motor:** `scripts/engine_validation.py` valida la capacidad
  real con un arnés SOLO-server (nunca arranca bot/Telegram/Flet). Si el motor
  no sostiene el N configurado, el veredicto capa el límite efectivo (hasta `1`),
  se registra `event=engine_capacity_degraded` y `/v1/status` lo refleja. Un
  SKIP no escribe veredicto: **nunca** se finge paralelismo. Detalle en
  [`docs/api/engine-validation.md`](docs/api/engine-validation.md).

### 6.6 Contrato v2, alcance y no-goals

El runtime es **v2-only** (OpenCode 2.6.6, `/api/*`); no hay adaptador
multi-versión ni fallback silencioso a v1. El contrato público `/v1`, los
frontends (Telegram/Flet/APK), presenters, router de permisos, auth, envelopes,
idempotencia y esquema de estado no cambian: la migración preserva el
comportamiento observable.

- **Salud/versión:** `GET /api/info` autenticado con JSON `version >= 2`; un
  `200` HTML, `401`, JSON inválido o versión v1 se rechazan sin arrancar.
- **Auth:** usuario fijo `opencode`; `OPENCODE_PASSWORD` preferida y
  `OPENCODE_SERVER_PASSWORD` como fallback heredado. No hay variable de
  usuario; las contraseñas nunca se registran.
- **Datos:** SQLite directo `mode=ro` (`session_v2`/`session_message`/
  `session_part` + unión legacy); `opencode session list --format json` mapea
  ms a la vista; nunca se ejecuta la CLI de base de datos.
- **Catálogo:** `/api/provider` + `/api/model?types=chat` con
  `location[directory]`; filtro estricto y orden del servidor; respaldo
  `opencode models` en líneas planas (sin flag verbose) y luego alias.
- **CLI:** NDJSON v2 con error de nivel superior; `--session` continúa o crea;
  en modo no interactivo los permisos se auto-rechazan (limitación
  documentada).

**No-goals diferidos:** adaptador multi-versión/soporte v1; descubrimiento o
emparejamiento del servicio en segundo plano, contraseña central o
auto-adopción del puerto 28894; rollout/canary/telemetría de drift de versión;
sondas ampliadas de ubicación/DB en Windows/Linux; rediseño de esquema
DB/read-model; auto-aprobación de permisos CLI con `--auto` y `--thinking`;
replay SSE durable/reconstrucción de event-log; adjuntos/files/skills/agents
en prompts (solo se envía texto).

---

## 7. Comandos

### 7.1 Tabla completa

| Comando | Handler | Comportamiento real |
|---|---|---|
| `/start` | `handlers/commands.py` | Mensaje de bienvenida |
| `/help` | `handlers/commands.py` | Lista de comandos |
| `/status` | `handlers/commands.py` | Sesión activa, ID, modelo, rama git, primera/última interacción, prompts, uptime |
| `/new` | `handlers/commands.py` | Limpia el ID de la sesión activa |
| `/model [alias]` | `handlers/commands.py` | Muestra o cambia el modelo efectivo (`SessionStore.set_model`) |
| `/config [key] [value]` | `handlers/commands.py` | Lee o escribe settings por chat |
| `/health` | `handlers/commands.py` | Versión, uptime, usuario del bot, conectividad, sesiones OpenCode, workdir, modelo |
| `/cancel` | `handlers/commands.py` | Cancela el prompt en ejecución de esa conversación |
| `/session new\|list\|switch\|delete\|info\|discover\|adopt` | `handlers/sessions.py` | Gestión multi-sesión |
| `/open <prompt>` | `handlers/commands.py` | Envía un prompt explícito |
| `/wdir [proyecto]` | `handlers/ci.py` | Lista o cambia el workdir entre proyectos con `.git` |
| `/pr [título]` | `handlers/ci.py` | Crea rama, commit, push y PR con `gh` |
| `/update` | `handlers/ci.py` | Apagado graceful con exit code 42 |
| `/session_preview` | `handlers/admin.py` | Diagnóstico: estado local + sesiones OpenCode |
| `/test_md` | `handlers/admin.py` | Prueba de renderizado MarkdownV2 |
| _(texto libre)_ | `handlers/messages.py` | Prompt directo a la sesión activa |
| _(nota de voz)_ | `handlers/messages.py` | Descarga, transcribe y ejecuta |
| _(botón de permiso)_ | `handlers/permissions.py` | Resuelve `perm:<id>:<once\|always\|reject>` |

### 7.2 `/config`

```text
/config                    # muestra model, timeout, workdir, provider
/config model pro          # escribe la clave superior model (igual que /model)
/config timeout 900        # entero (0, 86400]
/config workdir <ruta>
/config provider opencode
```

`/config <key>` sin valor muestra el valor efectivo con defaults.

### 7.3 `/model`

- Sin argumentos: muestra el modelo actual.
- Con argumento: resuelve alias (`pro`, `flash`, `m3`, …) y
  guarda el valor en la clave superior `model`.

### 7.4 `/session`

| Subcomando | Efecto |
|---|---|
| `/session new <nombre>` | Crea una sesión (ID `null`) y la activa |
| `/session list` | Lista sesiones del bot + sesiones OpenCode no adoptadas |
| `/session switch <nombre>` | Cambia la activa |
| `/session delete <nombre>` | Borra localmente y en OpenCode si tiene ID |
| `/session info [nombre]` | Detalle; sin nombre usa la activa |
| `/session discover` | Lista sesiones OpenCode y su estado de adopción |
| `/session adopt <id> <nombre>` | Adopta un ID real; nombre `[a-zA-Z0-9_-]{1,30}` |

### 7.5 `/wdir`

- Sin argumentos: lista proyectos bajo `OPENCODE_WORKDIR` que contengan `.git`.
- Con argumento: resuelve por nombre, alias o prefijo; si hay ambigüedad,
  muestra candidatos.
- Persiste `settings.workdir`; afecta al próximo prompt.

### 7.6 `/pr`

Pipeline de cinco etapas en `PullRequestService`:

1. `git checkout -b feature/<slug>-<hex4>`
2. `git add .`
3. `git commit -m <título>`
4. `git push -u origin <rama>`
5. `gh pr create --title <título> --body <body> --base main --head <rama>`

El body sale de `CHANGELOG.md` del workdir (se lee y se **elimina**); si no
existe, usa `PR generated via Telegram Bot.`. Sin cambios para commitear,
devuelve a la rama base y responde `No hay cambios para commitear`.

Requisitos: `git`, `gh` instalado y autenticado, permisos de escritura.

### 7.7 `/update`

El handler no llama `os._exit` directamente: escribe `exit_code = 42` y activa
`stop_event`. `run_bot()` ejecuta el apagado graceful y termina con
`sys.exit(42)`. El reinicio es local del proceso bot: `launcher.bat` detecta el
código 42, ejecuta `git checkout main`, `git pull origin main` y reinicia solo
`python bot.py`; `api_main.py` y el motor OpenCode continúan y los turnos activos
no se cancelan.

---

## 8. Permisos

La política vive en la configuración del agente (`opencode.json`), no en el
bot. Cada clave (`bash`, `edit`, `read`, `external_directory`, …) se resuelve a
`allow`, `ask` o `deny`; gana la última regla que coincide.

Flujo:

1. El servidor emite `permission.asked`.
2. `OpenCodeServerBackend` lo convierte en `PermissionRequest`.
3. `PermissionRouter.request_permission()` lo pasa al presenter registrado por
   la API (`ApiPermissionPresenter`), que resuelve la conversación dueña con
   `SessionConvIndex` (registrado al crear/abrir/adoptar/cambiar sesión y antes
   de submit) y emite `permission.asked` en el sink SSE de esa conversación
   (`telegram:{chat_id}` o `api:{client_id}`).
4. En Telegram, `TelegramPermissionConsumer` recibe el evento de su propio
   stream (sin broadcast a otros chats ni a todos los `ALLOWED_CHAT_IDS`) y
   envía el prompt con botones inline `perm:<id>:<reply>` solo al chat dueño.
   Los pendientes se recuperan con `GET /v1/permissions` al reconectar.
5. La respuesta del usuario llega por callback a `handlers/permissions.py` →
   `POST /v1/permissions/{id}/reply`. Flet resuelve permisos por `/v1`.
6. El primer `resolve_from_ui()` gana; los clics duplicados se ignoran.
   `permission.resolved` edita el mensaje original (respuesta, timeout o vía).
7. El backend responde al servidor con
   `POST /api/session/{session_id}/permission/{request_id}/reply` con cuerpo
   `{decision, message?}` (`once`/`always`/`reject`) y espera `204`.

Reglas:

- `OPENCODE_PERMISSION_TIMEOUT=0` (default): espera al humano indefinidamente.
- `>0`: auto-rechaza tras N segundos (más 1 s de gracia en el backend).
- Sin presenters: rechazo inmediato (fail closed).
- Si la decisión no se pudo aplicar en el servidor, se marca
  `permission_reply_not_accepted` y la UI lo muestra.
- Los mensajes "no aceptado" y timeout se siguen reflejando en el chat dueño.
- `external_directory` controla accesos fuera del worktree.
- `tools` está deprecado; prefiere `permission` para conservar los diálogos.

---

## 9. Taller dev (Flet) y APK principal

### 9.1 Ejecución

`flet_app` es la **UI compartida** del APK Android (interfaz principal) y del
taller de desarrollo desktop/web (dev-only), sin fork. Es un **cliente
HTTP/SSE** de la API `/v1`, no un composition root: no construye el core ni abre
un segundo `SessionStore`. Habla con la API a través de
`GatewayClient`/`HttpGateway` (REST + SSE) y resuelve los permisos por
`/v1/permissions`. El runtime se distingue con `FLET_APP_RUNTIME`
(`apk`/`workshop`, fail-closed a `apk` si hay storage) — ver
[ADR 0003](docs/adr/0003-apk-first-workshop-telegram.md).

- **APK Android (producto principal):** entry raíz `main.py` + config
  `[tool.flet]`; build **manual** con Flutter 3.44.8, JDK 17 y Android SDK
  (`.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13`), sin
  CI; onboarding/Ajustes in-app URL HTTPS + código → `POST /v1/pairing/exchange`
  (nunca `/v1/pairing/code` en dispositivo); token/URL/estado en
  `FLET_APP_STORAGE_DATA`. Checklist en [docs/flet-apk.md](docs/flet-apk.md).
- **Taller Flet dev-only:** mismo `flet_app`, se lanza en Windows con
  `run_workshop.bat` (define `FLET_APP_RUNTIME=workshop`) o manualmente con
  `.venv\Scripts\flet.exe run flet_app/main.py`; conserva `.env`/loopback y el
  pairing de desarrollo puede usar `/v1/pairing/code` solo en el host. Usa el
  extra `workshop` (`pip install -e ".[dev,workshop]"`). No se distribuye.

```bash
# Taller dev-only (desde la raíz, con la API levantada)
pip install -e ".[dev,workshop]"
FLET_APP_RUNTIME=workshop flet run flet_app/main.py
```

### 9.2 Pantallas, componentes y tokens

- `flet_app/screens/chat_screen.py`: top bar, greeting, conversación, composer y
  `set_edit_mode`.
- `flet_app/screens/explorer_screen.py`: vista **pura** del explorador
  (breadcrumb, lista plana, CRUD y CTA). Recibe datos por
  `render`/`set_error`/`set_loading` y emite su intención por callbacks.
- `flet_app/components/`: `app_background`, `composer`, `drawer`,
  `footer_profile`, `greeting`, `message_bubble`, `model_picker`,
  `search_placeholder`, `section_header`, `sidebar_tile`, `status_strip`,
  `top_bar`.
- `flet_app/core/design_system.py`: tokens visuales; `navigation.py`: `ScreenHost`
  (swap de controles, sin router); `session_buckets.py`: agrupación pura por
  fecha (hoy, ayer, últimos 7/30 días, anteriores).
- `flet_app/ui_strings.py` y `flet_app/flet_strings.py`: copy de la UI compartida.
- `flet_app/screens/onboarding_screen.py` y `settings_screen.py`: onboarding y
  Ajustes reales (URL/código/estado, re-emparejar, desconectar).

### 9.3 Capa de datos headless

`flet_app/data/` concentra la lógica de la UI compartida **sin importar `flet`**:

- `sidebar.py`: `SidebarSnapshot` (contrato de datos) y `SidebarController`
  (`load`, `select`, `new_chat`, `rename` y un `toggle` síncrono). Superpone los
  títulos guardados para que un rename sea visible.
- `session_switch.py`: `SessionSwitcher` (ver 9.5).
- `explorer.py`: `ExplorerController` (navegar, CRUD, seleccionar, recientes).
- `model_selector.py`: `ModelSelectorController` (catálogo por proveedor y
  selección).
- `status_strip.py` y `state.py`: `LoadState`/`Loadable` compartidos
  (`idle` → `loading` → `ready`/`empty`/`error`).

Las vistas solo pintan snapshots y emiten callbacks; `tests/test_flet_data_boundary.py`
impone el límite.

### 9.4 Puertos

- `FletChatView` implementa `ChatView`; `source_label = "📱 App"` (UI compartida
  APK + taller).
- `FletPermissionPresenter` muestra `ft.AlertDialog` modales, uno a la vez, con
  cola acotada para solicitudes simultáneas.
- La UI compartida no usa un `FrontendGate` local: la autenticación es el bearer
  token de la API (ver §10.3).
- La identidad real de la conversación la fija el bearer token como
  **`api:{client_id}`**; `flet:local` (`flet_app/keys.py`) queda solo como clave
  local de los controladores y como bucket legado de migración. Telegram usa
  identidad `telegram:{chat_id}` con su token por chat (ver §10.2).

### 9.5 Sesiones recientes y cambio de sesión

- `SidebarController.load()` reúne conversaciones, sesión activa, workdir
  efectivo, modelo y perfil; `session_buckets.py` las agrupa por fecha.
- `SessionSwitcher.switch(real_id)` **omite** la sesión que el chat ya muestra
  (`current_real_id`) para cerrar el drawer sin recargar (BUG #2) y cachea el
  historial por `real_id`: la primera visita lee el agente y las siguientes
  salen sin I/O hasta que un prompt o un chat nuevo invalida la caché.
- `SidebarController.select()` actualiza el resaltado en el snapshot sin volver a
  consultar el historial (FD-04).

### 9.6 Explorador de directorios

- `ExplorerController` opera sobre `WorkdirService` v2: `list_dir`,
  `create_child` (con `init_git`), `rename`, `delete`, `select` y `recent`.
- `ExplorerScreen` es vista pura: tocar una fila **entra**; solo el CTA «Usar
  esta carpeta» **selecciona**, y una carpeta sin `.git` pide confirmación. Las
  cinco carpetas recientes se muestran solo en la raíz del explorador.
- `ExplorerPresenter` (en `main.py`) desactiva las acciones mientras hay una
  operación en vuelo y las reactiva en `finally`, incluidas las rutas de error.

### 9.7 Modo de edición

- El lápiz de la top bar entra al modo edición: los títulos ligados al bot se
  vuelven `TextField` en línea (los huérfanos quedan de solo lectura) y el lápiz
  pasa a confirmar.
- `save` es el único escritor: cada título no vacío y modificado se persiste vía
  `SidebarController.rename`; no hay autoguardado.
- Si el rename falla, aparece un SnackBar y el modo edición **sigue activo** con
  los valores escritos para reintentar.

### 9.8 Render de Markdown

- `flet_app/flet_chat_view.py` convierte cada turno con `build_markdown` y lo
  pinta en un `ft.Markdown` dentro de una columna desplazable; `render_history`
  reconstruye una conversación desde el historial.
- El texto del asistente conserva encabezados, listas, código y énfasis; los
  turnos en blanco se omiten.

### 9.9 Arranque, pairing y reconexión

- `main()` monta la UI y actúa como cliente de la API: no construye el core ni
  adopta/lanza el servidor OpenCode; el lifecycle del servidor pertenece al
  proceso de la API (`api_main.py`).
- **APK (exchange-only):** el onboarding pide URL HTTPS + código y canjea solo
  `POST /v1/pairing/exchange`; persiste token/config/estado bajo
  `FLET_APP_STORAGE_DATA` (`flet_client.json`, `flet_client_config.json`,
  `flet_client_state.json`); un token preseed reutiliza el emparejamiento sin
  pedir código; **Ajustes** edita URL, re-empareja y desconecta; un `401` lleva a
  re-emparejar.
- **Taller dev-only:** conserva `.env`/loopback; el primer arranque puede usar
  `/v1/pairing/code` desde el host y persistir el token en
  `data/flet_client.json` (fallback dev fuera de storage). Las lecturas y
  escrituras van por `HttpGateway`.
- El pump SSE (`FletEventPump`) se reconecta con `Last-Event-ID`/backoff, pausa
  en background y **nunca** aborta un turno en curso (O9 / R-FLET-05).
- El workdir inicial proviene de la API (`workdir_source.roots()`), no de un
  default local; al cerrar la app no se detiene la API ni el servidor OpenCode.

### 9.10 Empaquetado

`pyproject.toml` declara los extras `gui` (`flet==1.0.3`) y `workshop`
(`flet[cli,desktop,web]==1.0.3`, dev-only), la config `[tool.flet]`/
`[tool.flet.android]` (identidad, deps, split, override `jni`, `allowBackup`,
excludes exactos) y los paquetes del core, e **incluye** `flet_app` en
`[tool.setuptools].packages` junto con sus subpaquetes `flet_app.components`,
`flet_app.core`, `flet_app.data` y `flet_app.screens`, además de `contracts` y
`main` en `py-modules`. El build real del APK es manual
(`.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13`; ver
[docs/flet-apk.md](docs/flet-apk.md)) y no corre en CI. Funciona tanto en modo
editable como en una instalación no editable.

---

## 10. Autenticación

### 10.1 Telegram (allow-list + token por chat)

- `ALLOWED_CHAT_IDS` sigue siendo la allow-list.
- `load_telegram_config()` la valida y actualiza en sitio.
- `run_bot()` guarda `TelegramGate(ALLOWED_CHAT_IDS)` en
  `bot_data[GATE_KEY]`.
- `@authorized` (`handlers/__init__.py`) resuelve el gate y llama
  `authorize_request()`; si el gate falta o deniega, registra y retorna sin
  responder al chat.
- Cada chat autorizado opera contra `/v1` con su propio bearer token, emitido
  por loopback y fijado a la identidad `telegram:{chat_id}`. El bot lo lee de
  `data/telegram_tokens.json`.
- Si falta el token o fue revocado, `@authorized` captura `GatewayAuthError`,
  responde al chat con el comando de provisión y la instrucción de reiniciar el
  bot, y registra `event=telegram_token_missing_user_notified` una vez por chat.
  El arranque no falla: solo omite el pipeline SSE de ese chat
  (`event=telegram_token_missing`) para que `/help` y `/start` sigan
  respondiendo.
- `@authorized` y los callbacks de permisos también pasan por el gate.

### 10.2 Provisión de tokens por chat (loopback admin)

- `POST /v1/admin/chat-tokens {"chat_id": N}` (solo loopback) emite un token
  `sha256`-only con identidad fijada `telegram:N` y devuelve
  `{token, client_id, identity}` una sola vez.
- `DELETE /v1/admin/chat-tokens/{client_id}` (solo loopback) lo revoca; la
  siguiente petición con ese token responde `401`.
- `scripts/provision_chat_token.py issue <chat_id>` y
  `scripts/provision_chat_token.py revoke <client_id>` son el CLI operativo.
  `issue` persiste en `data/telegram_tokens.json` vía `ChatTokenStore` (con
  `--no-persist`/`--print-only` solo imprime y con `--tokens-path` usa otra
  ruta); `revoke` quita la entrada local si la API confirma `revoked=true`.
- El arranque del bot tolera tokens faltantes: registra
  `telegram_token_missing`, omite el pipeline SSE del chat y mantiene `/help` y
  `/start`; los handlers que usan el gateway responden con el comando de
  provisión y registran `telegram_token_missing_user_notified` una vez por chat.
- La identidad se deriva únicamente del bearer token; los headers de delegación
  (`X-Conversation-Key`, `X-Telegram-Chat-Id`, etc.) se ignoran por defecto.
- La migración de esquema de `TokenStore` es aditiva e idempotente; los tokens
  legacy sin identidad siguen resolviendo `api:{client_id}` (APK/taller Flet).

### 10.3 APK, taller Flet y pairing

- La UI compartida se autentica contra la API con un **bearer token**.
- **APK (producto principal, exchange-only en dispositivo):** el onboarding pide
  URL HTTPS y código y canjea únicamente `POST /v1/pairing/exchange` (nunca
  `/v1/pairing/code`); persiste token/URL/estado bajo `FLET_APP_STORAGE_DATA`
  (`flet_client.json`, `flet_client_config.json`, `flet_client_state.json`); un
  token preseed reutiliza el emparejamiento; **Ajustes** permite editar URL,
  re-emparejar o desconectar; un `401` lleva a re-emparejar.
- **Taller Flet dev-only:** conserva `.env`/loopback; puede generar el código de
  pairing con `POST /v1/pairing/code` desde el host y guardar el token en
  `data/flet_client.json` (fallback dev fuera de storage).
- El token de pairing fija el `client_id`, que determina la clave de
  conversación `api:{client_id}` (ver §9.4).
- El acceso físico al dispositivo ya no es el límite de seguridad: el control
  vive en la API (bind loopback por defecto, pairing y provisión de chat solo
  por loopback y tokens revocables).

---

## 11. Logging

### 11.1 Configuración

`core_config.setup_logger()` se llama **una vez** como primera acción de cada
entry point (`api_main.py`, `bot.py`, `flet_app/main.py`) y en
`tests/conftest.py` con un archivo temporal. Importar módulos no configura
logging.

- `BOT_LOG_FORMAT=text`: `key=value` legible y greppable.
- `BOT_LOG_FORMAT=json`: una línea JSON por registro (útil para `jq`/Loki).
- `BOT_LOG_FILE`: archivo rotativo de 5 MB con 3 backups.
- Consola: nivel DEBUG, prefijo corto.
- Archivo: nivel DEBUG, incluye `[req=<request_id>]` y el nombre completo del
  logger.

`get_module_logger(__name__)` namespaced bajo `opencode_bot.*` para que todos
los registros propaguen a los handlers de `setup_logger()`.

### 11.2 Campos y privacidad

- `request_id` se propaga por `contextvars` y lo inyecta `RequestIdFilter`.
- `chat_id` se transforma siempre en `chat_id_masked` (primeros 2 y últimos 2
  dígitos).
- `mask_conversation_key()` conserva el namespace: `telegram:86******27`,
  `flet:lo*al`.
- Las credenciales en prompts se redactan antes de loggear (`sk-`, `Bearer `,
  `token=`, etc.).
- `log_exception()` escribe en `opencode_bot.swallowed.<module>` con
  traceback; `SWALLOWED_LOG_LEVEL` es el interruptor único.

### 11.3 Eventos representativos

`bot_start`, `bot_stop`, `handler_entry`, `handler_exit`, `unauthorized`,
`prompt_start`, `prompt_received`, `prompt_complete`, `prompt_error`,
`prompt_cancelled`, `session_created`, `session_switched`, `session_deleted`,
`session_reset`, `session_id_captured`, `model_changed`,
`conversation_key_migrated`, `subprocess_start`, `subprocess_complete`,
`subprocess_timeout`, `subprocess_error`, `opencode_response_delivered`,
`delivery_partial`, `permission_asked`, `permission_resolved`,
`permission_timeout`, `permission_cancelled`, `permission_budget_expired`,
`permission_turn_ended`, `opencode_server_*`, `transcribe_voice*`.

---

## 12. Tests

### 12.1 Estado actual

En `main` la suite recolecta **2,501 tests** con `pytest --collect-only -q --strict-markers`.
En Windows, `pytest -q` (default) ejecuta **2,495 aprobadas y 6 omitidas**: incluye
4 pruebas `e2e` que se omiten sin `RUN_ENGINE_HARNESS=1` y 2 pruebas exclusivas de
POSIX preexistentes.

```bash
# Suite completa no-e2e (default)
.venv\Scripts\python.exe -m pytest -q --timeout=120

# Subset fast oficial (sin subproceso, red/socket ni motor real)
.venv\Scripts\python.exe -m pytest tests/ -m "not slow and not integration and not architecture and not e2e" -q --timeout=120

# Tiers
.venv\Scripts\python.exe -m pytest tests/ -m integration -q --timeout=120
.venv\Scripts\python.exe -m pytest tests/ -m architecture -q --timeout=120

# E2E opt-in (omitido por defecto)
$env:RUN_ENGINE_HARNESS = "1"; .venv\Scripts\python.exe -m pytest tests/e2e -m e2e --timeout=0
# POSIX: RUN_ENGINE_HARNESS=1 .venv/bin/python -m pytest tests/e2e -m e2e --timeout=0

# Un archivo
.venv\Scripts\python.exe -m pytest tests/test_session_store.py -v

# Cobertura (requiere el extra nightly con pytest-cov==6.0.0)
.venv\Scripts\python.exe -m pip install -e ".[dev,gui,nightly]"
.venv\Scripts\python.exe -m pytest --cov=. --cov-report=term-missing --timeout=120
```

Configuración en `pyproject.toml`: `asyncio_mode = "auto"`, `testpaths =
["tests"]`, `--strict-markers` y marcadores registrados `unit`, `component`,
`integration`, `architecture`, `static`, `e2e` y `slow`. `pytest-timeout==2.4.0`
vive en el extra `dev`; CI usa `--timeout=120` y e2e usa `--timeout=0`. La
cobertura corre en el job no requerido `coverage` de `ci.yml` y en `nightly`
con umbral `--cov-fail-under=90` (línea base actual ~93.6 %); `pytest-cov==6.0.0`
vive en el extra `nightly`.

### 12.2 Estrategia de la pirámide

Cada test tiene exactamente una categoría (si no, `pytest.UsageError`); `slow`
es ortogonal y se excluye del subset `fast`. El auto-clasificador de
`tests/conftest.py` asigna un default por ruta y los overrides por
comportamiento viven en `tests/pyramid_classification.py`.

| Capa | Definición | Cantidad actual |
|---|---|---:|
| `unit` | Unidad aislada con colaboradores hand-faked y sin I/O real | 1342 |
| `component` | UI/API/controlador con fakes; sin store/DB/red real | 541 |
| `integration` | Dos o más colaboradores reales cruzando un seam (store/DB/API/gateway/loopback) | 480 |
| `architecture` | Guardrail de frontera/imports con intérprete Python fresco | 56 |
| `static` | Chequeo AST/fuente/import-scan sin proceso | 78 |
| `e2e` | Arnés del motor opt-in (`RUN_ENGINE_HARNESS=1`) | 4 |

Denominadores y reglas (compartidos con `docs/governance.md`):

- `B = unit + component + integration = 2,363`; `G = architecture + static = 134`;
  `E = e2e = 4`; `T = B + G + E = 2,501`.
- `unit`: 1,342 / 2,363 = **56.79 %** (PASS, guía 50–65 %, warning no bloqueante).
- `component`: 541 / 2,363 = **22.89 %** (PASS, guía 15–25 %).
- `integration`: 480 / 2,363 = **20.31 %** (PASS, guía 15–25 %).
- Gate duro `unit + component`: 1,883 / 2,363 = **79.69 %** (PASS, ≥75 %).
- Guardrails `G/T`: 134 / 2,501 = **5.36 %** (WARN; objetivo ≤5 %, warning 5–8 %,
  bloqueante >8 %).
- E2E `E/T`: 4 / 2,501 = **0.16 %** (PASS; objetivo ≤2 %, bloqueante >2 %).

Presupuestos de ejecución (local Windows):

| Subset | Presupuesto |
|---|---:|
| `fast` | ≤ 90 s (stretch 60 s) |
| `integration` | ≤ 120 s |
| `architecture` | ≤ 60 s (batcheado, un hijo por grupo) |
| Full secuencial (`fast + integration + architecture`) | ≤ 270 s |
| CI wall-clock por PR (jobs paralelos) | ≤ 3 min |

Ningún test conductual del subset `fast` debe superar 1 s; los tests >1 s no
optimizados se marcan `slow`. El guard estático `tests/test_pyramid_metrics.py`
está exento de la regla de 1 s y tiene objetivo ≤ 2 s.

### 12.3 Hermeticidad, dedupe y métricas

- `tests/seam_support.py` provee `clean_env` (allowlist) y sondas batch con
  dotenv no-op en hijos de prueba; el default suite no depende de `.env` ni usa
  motor o red reales y los tests usan fixtures `tmp_path`.
- La caracterización quedó en **96 tests** de 100 originales: 4 duplicados
  exactos retirados con inventario 1:1 y tiers preservados.
- `scripts/test_metrics.py` (`--collect-only`, proporciones, `--durations`,
  `--check`) es una herramienta de desarrollo/verificación local, no un gate de
  CI; el guard `tests/test_pyramid_metrics.py` sí corre dentro de `fast`.
- Reglas de gobernanza y ruleset: [docs/governance.md](docs/governance.md). Los
  seis resúmenes `.md` de `docs/pyramid-audit/` están versionados; los datos
  generados `.txt`/`.tsv` de esa carpeta están ignorados por git. Índice de
  documentación: [docs/README.md](docs/README.md).

### 12.4 Grupos importantes

| Grupo | Archivos | Qué verifica |
|---|---|---|
| Límite del core | `test_core_isolation_boundary.py`, `test_config_split.py`, `test_core_strings.py`, `test_flet_data_boundary.py` | `services/` no importa frontends; config importable sin Telegram; el core no decide copy; `flet_app/data/` no importa widgets |
| Caracterización | `test_characterization_*.py` (wdir, voice, session routing/info, pr, config) | La extracción no cambió comportamiento |
| Sesiones | `test_session_store.py`, `test_session_store_migration.py`, `test_session_service.py`, `test_session_commands.py`, `test_session_switch.py`, `test_session_capture.py`, `test_session_buckets.py` | CRUD, migración, backup, routing tipado, skip + caché, bucketing |
| Backends | `test_opencode_server_backend.py`, `test_opencode_server_client.py`, `test_opencode_server_manager.py`, `test_opencode_sessions.py`, `test_opencode_db.py` | SSE, permisos, lifecycle, SQL directo |
| Modelos | `test_model_catalog.py`, `test_model_picker.py` | Fuentes en cascada, caché, agrupación por proveedor |
| Workdir | `test_workdir_service.py`, `test_workdir_paths.py`, `test_workdir_failure_copy.py`, `test_effective_workdir.py`, `test_explorer_screen.py` | Precedencia, perímetro, CRUD, recientes |
| Permisos | `test_permission_router.py`, `test_permission_callback.py`, `test_telegram_permission_presenter.py`, `test_flet_permission_presenter.py` | Rendezvous, timeouts, presenters |
| Flet | `test_flet_render.py`, `test_flet_lifecycle.py`, `test_flet_data_controllers.py`, `test_edit_mode.py`, `test_navigation.py`, `test_drawer.py`, `test_status_strip.py` | Render, warm-up, controladores, modo edición, pantallas |
| Logging | `test_log_*.py`, `test_json_formatter.py`, `test_keyvalue_formatter.py` | Formatters, propagación, request_id |
| Servicios | `test_prompt_service_live_progress.py`, `test_workdir_service.py`, `test_pull_request_service.py`, `test_transcription_service.py`, `test_status_service.py`, `test_health_service.py`, `test_settings_service.py` | Lógica de negocio |
| Telegram HTTP/SSE | `test_telegram_event_pump.py`, `test_telegram_turn_renderer.py`, `test_telegram_permission_consumer.py`, `test_chat_token_store.py`, `test_provision_chat_token.py`, `test_env_example.py`, `test_launchers.py`, `tests/integration/test_telegram_http.py` | Pump/renderer/permisos por chat, tokens y provisión, arranque de dos procesos |
| Auth | `test_authorized.py`, `test_frontend_gate.py`, `tests/api/test_tokens.py`, `tests/api/test_auth.py`, `tests/api/test_admin_chat_tokens.py` | Autorización, identidad por token fijado, provisión/revocación loopback |

---

## 13. CI/CD y despliegue

### 13.1 GitHub Actions

`.github/workflows/ci.yml` corre en push a `main` y en Pull Requests:

- job `fast` (Python 3.12): `pip install -e ".[dev,gui]" -c requirements.txt`,
  `ruff check .`, `mypy . --strict` y
  `pytest tests/ -m "not slow and not integration and not architecture and not e2e" -v --tb=short --durations=25 --timeout=120`;
- job `integration` (Python 3.12): `pytest tests/ -m integration -v --tb=short --durations=25 --timeout=120`;
- job `architecture` (Python 3.12): `pytest tests/ -m architecture -v --tb=short --durations=25 --timeout=120`;
- job `test` (matriz `[3.11, 3.13]`): suite completo no-e2e
  (`pytest tests/ -v --tb=short --timeout=120`); `test (3.12)` no se duplica
  porque lo cubren los tres tier jobs;
- job no requerido `coverage` (Python 3.12, extra `nightly`): `pytest tests/
  --cov --cov-report=xml --cov-report=term --cov-fail-under=90` y artefacto
  `coverage-xml-pr`;
- job no requerido `package` (Python 3.12): `pip wheel . --no-deps` con el
  `setuptools==84.2.1` fijado y verificación del contenido del wheel
  (`api_main.py`, `flet_app/main.py`, `services/opencode_v2/db.py`, `LICENSE`);
- todos los workflows declaran `permissions: contents: read`,
  `concurrency`, `timeout-minutes`, acciones fijadas por SHA completo con
  comentario de versión, e instalan con las constraints generadas desde
  `uv.lock` (`requirements.txt`).

Los required status checks del ruleset `Protect main` son `fast`, `integration`,
`architecture`, `test (3.11)` y `test (3.13)`; el ruleset usa `strict=false` y
bypass de admin. `.github/workflows/nightly.yml` (schedule y `workflow_dispatch`)
ejecuta `e2e` con `RUN_ENGINE_HARNESS=1` y `API_ENGINE_CAPACITY_PATH` temporal
(con skip explícito si `tests/e2e` no existe), y `coverage` con umbral 90
(`pytest-cov==6.0.0` en el extra `nightly`). `codeql.yml` (Python, build-mode
none) y `security.yml` (`pip-audit --requirement requirements.txt`) son checks
de seguridad separados y no requeridos. Gobernanza completa:
[docs/governance.md](docs/governance.md); runbooks operativos:
[docs/operations/](docs/operations/).

### 13.2 Pre-commit

`.pre-commit-config.yaml` usa:

- `astral-sh/ruff-pre-commit` con `ruff --fix` y `ruff-format`;
- `pre-commit/mirrors-mypy` con `--strict`, excluyendo
  `scripts/get_chat_id.py` y con dependencias fijadas por versión exacta
  (`python-telegram-bot==22.8`, `nest-asyncio==1.6.0`, `python-dotenv==1.2.3`,
  `openai==3.8.0`).

```bash
pip install pre-commit
pre-commit install
pre-commit run --all-files
```

### 13.3 Launchers Windows: fallback Telegram y taller dev

`launcher.bat` y `run_bot.bat` son los launchers del **fallback Telegram** (sin
VPS). `launcher.bat` es el babysitter de Windows de dos procesos:

1. Activa `.venv` si existe.
2. Arranca `python api_main.py` en su propia ventana (dueño de core, guard y
   motor).
3. Ejecuta `python bot.py` como cliente HTTP/SSE.
4. Si el código de salida del bot es `42` (`/update`): `git checkout main`,
   `git pull origin main` y vuelve a arrancar solo `python bot.py`; la API y el
   motor siguen corriendo.
5. Cualquier otro código: pausa y muestra el estado; la API sigue en su ventana.

`run_bot.bat` es el arranque manual de ambos procesos sin auto-restart; si el
bot sale con `42`, indica volver a ejecutarlo.

`run_workshop.bat` es el launcher dev-only del **taller Flet**: activa `.venv`,
define `FLET_APP_RUNTIME=workshop` y ejecuta
`.venv\Scripts\flet.exe run flet_app/main.py` (requiere
`pip install -e ".[dev,workshop]"`). No arranca la API ni el bot ni es el
producto: el producto se distribuye como APK Android (ver
[docs/flet-apk.md](docs/flet-apk.md)).

### 13.4 Exit code 42

`/update` activa el apagado graceful del proceso bot y termina con
`sys.exit(42)`. El launcher usa ese valor no estándar para distinguir una
actualización del bot de un fallo y reiniciar solo ese proceso.

---

## 14. Seguridad

- **Allow-list:** solo chats autorizados; denegación silenciosa con log.
- **Tokens:** bearer hash-only (`sha256`) en SQLite; tokens por chat fijados a
  `telegram:{chat_id}` (provisión y revocación solo por loopback) y tokens de
  pairing con identidad `api:{client_id}`. El token plano se devuelve una sola
  vez; los headers de delegación se ignoran.
- **Aislamiento de procesos:** `api_main.py` es el único dueño del core, del
  guard y del motor OpenCode, y el único escritor de `sessions.json`; el bot no
  abre SQLite, no toca el engine y solo habla `/v1` por HTTP/SSE.
- **Concurrencia acotada:** la misma sesión admite un solo turno; sesiones
  distintas hasta el límite **GLOBAL** `API_MAX_CONCURRENT_TURNS` (process-wide,
  compartido por todos los frontends). El exceso se rechaza con `409`
  (`session_busy`/`concurrency_limit`) y `Retry-After`, sin cola. Un veredicto de
  capacidad del motor puede degradar el límite efectivo (nunca fingir
  paralelismo). El sub-cap por-cliente es opcional y está apagado por defecto.
- **IDs de sesión:** se validan con `^ses_[A-Za-z0-9]+$` antes de consultar la
  DB; el SQL se interpola con escape de comillas (`''`) y la CLI no ofrece
  parámetros bind.
- **Servidor:** loopback por defecto, Basic auth obligatoria (usuario
  `opencode`; `OPENCODE_PASSWORD` preferida, `OPENCODE_SERVER_PASSWORD`
  heredada), ownership del proceso, rutas de sesión por id y
  `location[directory]` en endpoints con ubicación; el bot no se conecta al
  engine.
- **Permisos:** fail closed sin presenters; cada chat recibe solo sus permisos
  por SSE (sin broadcast); el humano decide `allow`/`always`/`reject`.
- **APK Android:** build manual fuera de CI; `allowBackup="false"`, sin
  `usesCleartextTraffic` activo (cleartext solo dev documentado), permisos
  mínimos (`INTERNET` + defaults de plataforma), TLS estándar sin `verify=False`,
  onboarding exchange-only (nunca `/v1/pairing/code` en dispositivo), token/URL/
  estado solo bajo `FLET_APP_STORAGE_DATA`, keystores y contraseñas de release
  fuera del repo (`FLET_ANDROID_SIGNING_*`/`--android-signing-key-*`); ver
  [docs/flet-apk.md](docs/flet-apk.md).
- **Logs:** `chat_id` enmascarado, claves de conversación enmascaradas,
  credenciales redactadas, password del servidor nunca se registra.
- **Secretos:** no commitear `.env` ni `data/telegram_tokens.json`; rotar el
  token de bot, los tokens de chat y la password. Divulgación responsable:
  [SECURITY.md](SECURITY.md); runbooks de respaldo, rotación, incidentes y
  modelo de amenazas en [docs/operations/](docs/operations/).

---

## 15. Troubleshooting

### El bot no responde

1. Verifica que el proceso esté vivo (`launcher.bat` o `python bot.py`).
2. Confirma que la API esté viva en `API_BASE_URL` (`GET /v1/health`).
3. Revisa `TELEGRAM_BOT_TOKEN`.
4. Confirma que el chat esté en `ALLOWED_CHAT_IDS` y que exista su token en
   `data/telegram_tokens.json`.
5. Busca `event=unauthorized`, `event=api_unavailable` o errores de red en
   `bot.log`.

### El bot no arranca: API no disponible

El bot consulta `GET /v1/health` con backoff acotado y falla con un mensaje
claro si la API no responde. Arranca `api_main.py` primero y confirma
`API_BASE_URL`. Al recuperar la API, el bot puede arrancar sin reinicio manual
de la API.

### El bot recibe `401` de la API

El token del chat falta, fue revocado o no coincide con la identidad esperada.
El bot responde con instrucciones accionables y registra
`event=telegram_token_missing_user_notified` (una vez por chat) cuando detecta
esta falta. Ejecuta de nuevo `scripts/provision_chat_token.py issue <chat_id>`
(esto persiste el token en `data/telegram_tokens.json`) y reinicia el bot; para
revocar usa `revoke <client_id>` (también elimina la entrada local). La
provisión y revocación solo funcionan desde loopback.

### `api_main.py` falla al arrancar por guard ocupado

Otro proceso posee el lock de `sessions.json` (`API_LOCK_PATH`). Detén la
instancia anterior; solo `api_main.py` adquiere el guard y construye el core.

### Falla al arrancar por `OPENCODE_PASSWORD`

El modo `server` exige Basic auth (`OPENCODE_PASSWORD`; si falta se acepta el
fallback heredado `OPENCODE_SERVER_PASSWORD`). Define la variable
(`openssl rand -hex 16`) o usa `OPENCODE_BACKEND=cli`.

### `OPENCODE_SERVER_HOST no es una dirección loopback`

Usa `127.0.0.1`, `::1` o `localhost`. Si el agente vive en otra máquina,
define `OPENCODE_SERVER_ALLOW_REMOTE=1` y protege el puerto con TLS y firewall.

### La respuesta nunca llega / SSE mudo

Verifica `OPENCODE_WORKDIR` y el workdir del chat (`/wdir` o `/config
workdir`): los endpoints con ubicación usan `location[directory]` y el SSE
global filtra por id de sesión. Confirma también `GET /api/info` autenticado y
que el evento corresponda a la sesión activa.

### Timeout de prompt

Aumenta `OPENCODE_TIMEOUT`. Recuerda que en modo servidor es un deadline idle:
los eventos lo reinician, y una espera de permiso lo suspende.

### `/pr` no encuentra cambios

El pipeline hace commit de todo (`git add .`). Si el árbol está limpio, responde
`No hay cambios para commitear`. Si no hay `CHANGELOG.md`, usa el body por
defecto; no genera un PR con body vacío.

### `gh: command not found` / autenticación

Instala GitHub CLI y ejecuta `gh auth login`. En Windows, `launcher.bat` agrega
`C:\Program Files\GitHub CLI` al `PATH`.

### `scripts/get_chat_id.py` no ve el token

El script lee `.env` de la **raíz** del repo (`parent.parent` desde
`scripts/`). Exporta `TELEGRAM_BOT_TOKEN` o crea el `.env` en la raíz.

### El taller Flet (o la UI compartida) no arranca

Para el taller dev-only instala el extra `workshop`:
`pip install -e ".[dev,workshop]"` y usa `run_workshop.bat`. Para solo la UI
compartida/APK, `pip install -e ".[gui]"`. `flet_app` y sus subpaquetes están
declarados en `[tool.setuptools].packages`, así que también funciona en una
instalación no editable. Si el taller no conecta a la API, revisa
`FLET_APP_RUNTIME=workshop` y `API_BASE_URL`; en el APK revisa URL HTTPS y
Ajustes.

### `opencode session list` no parsea

El parser espera el formato de dos o más espacios con `ses_...`, título y hora.
Si el CLI cambió, revisa `event=oc_session_parse_empty`. La ejecución de
prompts no depende de ese parseo: el ID llega explícito del backend.

---

## 16. Decisiones y ADRs

- [ADR 0001 — Core frontend-agnóstico](docs/adr/0001-frontend-agnostic-core.md):
  separación en tres capas, puertos y composition roots.
- [ADR 0002 — `ConversationKey` opaco](docs/adr/0002-conversation-key.md):
  claves namespaced y migración de `sessions.json`.
- [ADR 0003 — Producto APK-first, taller dev y fallback Telegram](docs/adr/0003-apk-first-workshop-telegram.md):
  jerarquía de clientes, layout Opción 1 (`main.py` raíz + `[tool.flet]`),
  alternativas rechazadas y taxonomía (`flet_app` compartido, `frontends/telegram`
  fallback, `clients/` follow-up).

Decisiones vigentes:

- **DI sobre globals:** `CoreStack`/`AppContainer`; facilita mocks y evita
  imports circulares.
- **Protocols sobre ABCs:** duck typing y mocks sin herencia.
- **`asyncio.Lock` + caché TTL:** menos I/O y acceso seguro en un solo event
  loop.
- **Apagado graceful:** `/update` ya no usa `os._exit`; activa `stop_event` y
  termina con `sys.exit(42)`.
- **`CHANGELOG.md` se consume en `/pr`:** se usa como body y se elimina; el
  `CHANGELOG.md` versionado en la raíz se restaura con git si se invoca `/pr`
  sobre este repositorio (ver [docs/operations/release.md](docs/operations/release.md)).
- **`CONTAINER_KEY`/`GATE_KEY` como constantes:** evitan magic strings en
  `bot_data`.

---

## 17. Notas para Linux/VPS

- El código es portable: `pathlib`, `shutil.which`, `asyncio`; la única rama
  Windows es `taskkill` en el backend CLI y las rutas de `gh` en
  `pull_request_service`.
- `launcher.bat` es exclusivo de Windows. En Linux usa dos servicios o un gestor
  de procesos (`systemd`, `supervisor`) para `api_main.py` y `bot.py`; reinicia
  solo el bot ante el exit code 42.
- Provisiona los tokens de chat con la API corriendo:
  `.venv/bin/python scripts/provision_chat_token.py issue <chat_id>`.
- **Sin VPS / despliegue local:** para levantar la API (`api_main.py`), construir
  el APK principal o usar el taller dev-only y el fallback Telegram en tu equipo
  y exponer la API por un túnel, consulta la sección
  [Quickstart sin VPS](README.md#quickstart-sin-vps) del README.
- Crea el venv e instala dependencias:

  ```bash
  python3 -m venv .venv
  . .venv/bin/activate
  pip install -e ".[dev,workshop]"
  # Cobertura/nightly opcional: pip install -e ".[dev,workshop,nightly]"
  ```

- Define las variables en el entorno o en `.env`; no depende de rutas de
  Windows.
- Mantén `OPENCODE_SERVER_HOST` en loopback. Si el agente está en otra máquina,
  usa `OPENCODE_SERVER_ALLOW_REMOTE=1` con TLS, firewall y password fuerte.
- El **APK Android** es el producto principal (build manual en una máquina con
  Flutter 3.44.8, JDK 17 y Android SDK; ver [docs/flet-apk.md](docs/flet-apk.md)).
  El taller Flet dev-only corre en tu equipo; en Linux sin display usa un túnel y
  conecta el APK al dispositivo. El fallback Telegram no necesita display.

---

## 18. Apéndice: estructura del repositorio

```text
Sdd-Orchestrator-Telegram-Bot/
├── main.py                         # Entry shim del APK (flet_app.main -> ft.run)
├── bot.py                          # Entry point de Telegram (fallback, cliente HTTP/SSE)
├── api_main.py                     # API HTTP/SSE; dueño de core, guard y motor
├── core_config.py                  # Config del core (sin SystemExit en import)
├── telegram_config.py              # Token + allow-list + fail-fast explícito
├── launcher.bat                    # Fallback Telegram: babysitter Windows (API + bot; exit 42 -> restart bot)
├── run_bot.bat                     # Fallback Telegram: arranque manual de ambos procesos
├── run_workshop.bat                # Taller dev-only Flet (FLET_APP_RUNTIME=workshop)
├── sessions.json                   # Persistencia local (escritor único: API; no versionada)
├── sessions.example.json           # Plantilla
├── pyproject.toml                  # Build-system, metadata, deps, ruff, mypy, pytest, [tool.flet]
├── uv.lock                         # Lock universal de dependencias (todas las extras)
├── requirements.txt                # Constraints fijadas generadas desde uv.lock (CI)
├── .env.example                    # Plantilla de variables
├── SECURITY.md / CONTRIBUTING.md / CODE_OF_CONDUCT.md / CHANGELOG.md / NOTICE / LICENSE
│
├── api/                            # API HTTP/SSE (/v1): routers, auth, SSE
├── contracts/                      # Leaf de DTOs compartidos (fuente única)
├── gateway/                         # GatewayClient: HTTP, in-process (tests/rollback), DTOs, errores
├── scripts/                         # engine_validation.py, get_chat_id.py, provision_chat_token.py, test_metrics.py
├── data/telegram_tokens.json       # Tokens por chat (local, no versionado)
│
├── services/                       # Core PTB-free
│   ├── composition.py              # build_prompt_stack() / CoreStack
│   ├── conversation.py             # ConversationKey
│   ├── chat_view.py                # ChatView / CoreStrings / ProgressHandle
│   ├── frontend_gate.py            # FrontendGate + authorize_request
│   ├── permissions.py              # PermissionPort / Presenter / Decision
│   ├── permission_router.py        # Rendezvous de permisos
│   ├── prompt_service.py           # Orquestación de prompts
│   ├── session_store.py            # Estado + migración
│   ├── session_service.py          # CRUD/discover/adopt
│   ├── session_commands.py         # Parser tipado de /session
│   ├── settings_service.py         # /config
│   ├── workdir_service.py          # /wdir (fachada)
│   ├── workdir_browser.py          # Navegación de directorios
│   ├── workdir_contract.py         # DTOs y errores tipados
│   ├── workdir_failures.py         # WorkdirFailureKind
│   ├── workdir_mutator.py          # create / rename / delete
│   ├── workdir_paths.py            # Perímetro home y symlinks
│   ├── pull_request_service.py     # /pr
│   ├── transcription_service.py    # Whisper
│   ├── status_service.py           # Datos de /status
│   ├── health_service.py           # Datos de /health
│   ├── conversations_service.py    # Historial de Flet
│   ├── agent_sessions.py           # Puertos de historial
│   ├── effective_workdir.py        # Workdir efectivo por conversación
│   ├── model_catalog.py            # Catálogo de modelos del selector
│   ├── ai_backend.py               # Protocol AIBackend
│   ├── ai_provider_factory.py      # Factory de providers
│   ├── opencode_cli_backend.py     # Rollback CLI
│   ├── opencode_server_backend.py  # Backend HTTP/SSE
│   ├── server_lifecycle.py         # Start/stop/supervisor (orquestado por api_main.py)
│   └── opencode_server/            # Manager, client, errores
│
├── frontends/telegram/             # Adaptadores de Telegram (fallback sin VPS)
│   ├── adapter.py                  # BotPort
│   ├── bot_port.py                 # Protocol de transporte
│   ├── chat_view.py                # ChatView + progreso
│   ├── message_sender.py           # MarkdownV2 + fallback + split
│   ├── formatting.py               # Troceo de mensajes (chunks)
│   ├── permission_presenter.py     # TelegramPermissionConsumer (permisos por chat)
│   ├── event_pump.py               # TelegramEventPump (SSE por chat)
│   ├── turn_renderer.py            # TelegramTurnRenderer
│   ├── token_store.py              # ChatTokenStore (data/telegram_tokens.json)
│   ├── gate.py                     # TelegramGate
│   ├── keys.py                     # telegram:{id}
│   ├── strings.py                  # CoreStrings de Telegram
│   └── container.py                # AppContainer
│
├── handlers/                       # Handlers delgados
│   ├── __init__.py                 # @authorized
│   ├── _guards.py                  # Narrowing tipado de Update
│   ├── commands.py                 # /start /help /status /new /model /config /health /cancel /open
│   ├── sessions.py                 # /session
│   ├── messages.py                 # Texto y voz
│   ├── permissions.py              # Callback de botones
│   ├── admin.py                    # /session_preview /test_md
│   └── ci.py                       # /pr /update /wdir
│
├── flet_app/                       # UI compartida: APK principal + taller dev-only (sin fork)
│   ├── main.py                     # Entry + cliente HTTP/SSE + ExplorerPresenter
│   ├── flet_chat_view.py           # ChatView + render de Markdown (source_label "📱 App")
│   ├── flet_permission_presenter.py
│   ├── edit_mode.py                # Modo edición del drawer
│   ├── flet_strings.py             # CoreStrings de Flet
│   ├── ui_strings.py               # Copy de la UI compartida
│   ├── keys.py                     # flet:local (legado local)
│   ├── components/                 # composer, drawer, top_bar, model_picker, …
│   ├── core/                       # design_system, navigation, session_buckets
│   ├── data/                       # sidebar, session_switch, explorer, model_selector, state
│   └── screens/                    # chat_screen, explorer_screen
│
├── formatting/markdown.py          # Limpieza neutral de output
├── locales/                        # i18n (es)
├── opencode/                       # Cliente CLI/DB de OpenCode
├── persistence/sessions.py         # DAL de sessions.json
├── utils/                          # logging, time_formatting
├── tests/                          # 2,501 tests (pirámide por marcadores)
├── docs/README.md                  # Índice de documentación
├── docs/flet-apk.md                # Guía del APK principal (build manual, TLS, checklist)
├── docs/adr/                       # ADR 0001, 0002, 0003 (APK-first / taller / Telegram fallback)
├── docs/api/                       # Contrato /v1, pairing, TLS/reverse proxy, engine validation
├── docs/governance.md              # Ruleset, CI, presupuestos y bandas
├── docs/operations/                # Runbooks: backup/restore, rotación, incidentes, threat model, release
├── docs/pyramid-audit/             # Resúmenes .md versionados; .txt/.tsv generados ignorados
├── docs/screenshots/               # capturas de la GUI (.jpg)
└── .github/                        # workflows ci/nightly/codeql/security, dependabot, templates, CODEOWNERS
```

### Archivos legados de la documentación anterior

Los siguientes ya **no existen** en `main` y no deben citarse como rutas
actuales:

- `config.py` → reemplazado por `core_config.py` + `telegram_config.py`.
- `services/container.py` → `frontends/telegram/container.py`.
- `services/telegram_adapter.py` → `frontends/telegram/adapter.py`.
- `services/message_sender.py` → `frontends/telegram/message_sender.py`.
- `services/bot_port.py` → `frontends/telegram/bot_port.py`.

---

*Documentación técnica del repositorio Sdd-Orchestrator-Bot. Estado:
`main`.*
