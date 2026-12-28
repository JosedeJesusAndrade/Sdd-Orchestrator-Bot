# Sdd-Orchestrator-Bot

Una **puerta de entrada personal al desarrollo con IA** con la **API HTTP/SSE `/v1` como producto** y un **split físico de dos procesos**: `api_main.py` es el dueño único del núcleo, del guard de `sessions.json` y del ciclo de vida del motor OpenCode.

La interfaz real del producto es el **APK Android** (código `flet_app` compartido + entry raíz `main.py`, configurado en `[tool.flet]`). La UI Flet de escritorio/web es el **taller de desarrollo dev-only** (mismo `flet_app` sin fork: `run_workshop.bat` con `FLET_APP_RUNTIME=workshop`). **Telegram es el fallback sin VPS** para operar sin dispositivo Android ni servidor dedicado. Todos son clientes HTTP/SSE del mismo contrato `GatewayClient`; Telegram usa un token por chat fijado a la identidad `telegram:{chat_id}`.

![Python](https://img.shields.io/badge/python-%3E%3D3.11-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-2495%20passing-brightgreen)
![mypy](https://img.shields.io/badge/mypy-strict-2A6DB2)
![ruff](https://img.shields.io/badge/ruff-clean-261230?logo=ruff&logoColor=white)
![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue)

## Qué es

El producto es la **API `/v1`** sobre el núcleo (`CoreStack`) que gestiona sesiones, prompts, permisos y concurrencia del agente, distribuida a través de un **APK Android** que es la interfaz principal y única real. Los clientes hablan con esa superficie a través de `GatewayClient`:

- **APK Android (principal):** `flet_app` compartido con onboarding/Ajustes in-app, emparejamiento exchange-only (`POST /v1/pairing/exchange`), almacenamiento en `FLET_APP_STORAGE_DATA` y build manual documentado en [docs/flet-apk.md](docs/flet-apk.md).
- **Taller Flet desktop/web (dev-only):** el mismo `flet_app` sin fork para iterar contra el contrato exacto del APK; se lanza con `run_workshop.bat` (`FLET_APP_RUNTIME=workshop`) y conserva `.env`/loopback. No se distribuye como producto.
- **Telegram (fallback sin VPS):** `frontends/telegram/` + `bot.py`, cliente HTTP/SSE con token por chat `telegram:{chat_id}` para operar sin VPS ni APK.

`InProcessGateway` se conserva solo para pruebas, herramientas internas y rollback. No hay lógica de negocio duplicada por frontend.

El diseño es **agnóstico del frontend**. Toda la lógica de negocio vive en un núcleo puro en `services/`; la API (`api/`), Telegram (`frontends/telegram/`, `handlers/`, `bot.py`) y la UI Flet compartida (`flet_app/`) son adaptadores delgados sobre ese núcleo. El proceso `api_main.py` es el único que llama a `build_prompt_stack()` y construye el grafo compartido; los clientes solo consumen `/v1`. Cambiar o añadir un frontend —o el backend de IA detrás del puerto `AIBackend`— nunca toca el dominio.

Telegram es **opcional** (fallback): si tienes el APK instalado o trabajas en el taller, la API corre sola con `api_main.py` y cualquier cliente se conecta por HTTP/SSE. Consulta [Quickstart sin VPS](#quickstart-sin-vps) para levantar la API en tu equipo, construir el APK o usar el fallback sin servidor dedicado.

Hoy el único backend de agente implementado y funcional es **OpenCode** (servidor HTTP por defecto, CLI como rollback). El puerto `AIBackend` es el punto de extensión previsto para **adaptadores futuros (Codex, Claude Code, …), que están en desarrollo** y todavía no forman parte de las funcionalidades disponibles.

### Telegram de un vistazo (fallback sin VPS)

| Comando | Qué hace |
|---|---|
| `/status` | Sesión activa, modelo y tiempo en línea |
| `/model <alias>` | Cambia de modelo (alias o id del catálogo) |
| `/session new · list · switch · delete` | Gestiona sesiones con nombre |
| `/config` | Modelo, timeout, directorio de trabajo y proveedor por chat |
| `/cancel` | Cancela el prompt en ejecución |
| `/open <prompt>` | Envía un prompt explícito |
| `/pr <title>` | Abre un PR de GitHub con `gh` |
| `/update` | `git pull` + reinicio limpio **solo del proceso bot** (código de salida `42`); la API y el motor siguen activos |
| _(texto libre)_ | Envía un prompt a la sesión activa |

La referencia completa de comandos está en [DOCUMENTACION.md](DOCUMENTACION.md) §7.

## Capturas de pantalla

![Chat con renderizado de Markdown legible](docs/screenshots/chat_app.jpg)

![Panel de sesiones con las sesiones recientes](docs/screenshots/sessions_history_app.jpg)

![Explorador de directorios con CRUD y carpetas recientes](docs/screenshots/directory_explorer_app.jpg)

![Selector de modelo](docs/screenshots/model_select_app.jpg)

## Funcionalidades

- **APK Android como interfaz principal.** Chat con streaming en vivo y Markdown legible, onboarding/Ajustes in-app, emparejamiento exchange-only, almacenamiento escribible bajo `FLET_APP_STORAGE_DATA`, reconexión con `Last-Event-ID` y build manual con checklist en [docs/flet-apk.md](docs/flet-apk.md).
- **Taller Flet dev-only.** El mismo `flet_app` en escritorio/web (`run_workshop.bat` / `FLET_APP_RUNTIME=workshop`) para desarrollar y validar el contrato `/v1` sin fork y sin empaquetar.
- **Telegram como fallback sin VPS.** Renderiza MarkdownV2 con fallback automático a texto plano y división de mensajes largos; transcripción opcional de notas de voz (Whisper) cuando `OPENAI_API_KEY` está definida.
- **Sesiones: cambiar, recientes, nueva.** Sesiones con nombre por conversación, agrupadas por recencia en el panel, con directorios de trabajo por sesión. El estado se persiste y es seguro entre hilos.
- **Permisos interactivos en APK/taller y Telegram.** Una `ask` del agente se convierte en botones en línea en Telegram o en un diálogo modal con scroll en la UI compartida `flet_app`. La espera humana no tiene límite por defecto y no consume el timeout del prompt.
- **Explorador de directorios.** Navega, crea, renombra, elimina y selecciona directorios de trabajo desde una vista de migas de pan, además de las cinco carpetas más recientes por conversación, con protección mediante un perímetro del directorio home y comprobaciones de escape por symlink.
- **Modo de edición.** Renombra en línea los títulos de las sesiones vinculadas desde el panel; si algo falla, el modo de edición permanece activo para que puedas reintentar.
- **Selector de modelo respaldado por el catálogo real.** El selector lee la lista `providers` en vivo del agente y muestra solo los modelos que el agente puede ejecutar, agrupados por proveedor, con el modelo activo de la conversación marcado.
- **Ciclo de vida del servidor con un supervisor.** El proceso API (`api_main.py`) adopta un `opencode serve` saludable o lanza el suyo propio, espera en `GET /api/info` (JSON v2, version >= 2) y lo supervisa; al apagarse solo detiene las instancias que él mismo inició. El bot ya no arranca ni supervisa el motor.
- **Una API, varios clientes.** La API `/v1` es el producto; el APK (principal), el taller Flet dev-only y Telegram (fallback) comparten el mismo contrato `GatewayClient` y el mismo núcleo en `api_main.py`.

## Motor OpenCode v2

El adaptador del motor es **v2-only** (OpenCode 2.6.6, superficie `/api/*`); el contrato público `/v1`, los frontends y los presenters no cambian.

- **Auth:** Basic auth con usuario fijo `opencode`; `OPENCODE_PASSWORD` es la preferida y `OPENCODE_SERVER_PASSWORD` queda como fallback heredado solo si la primera está vacía o ausente. No existe variable de usuario; las contraseñas nunca se registran en logs.
- **Salud/versión:** `GET /api/info` autenticado debe responder `200` JSON con `version >= 2`. Un `200` HTML, `401`, JSON inválido o una versión v1 se rechazan claramente sin arrancar un servidor.
- **Sesiones y prompts:** creación con `POST /api/session` (`title`, `location.directory`, `agent`, `model`, `id`); las sesiones existentes configuran modelo/agente con `POST /api/session/{id}/model` y `/agent` solo si difieren; `POST /api/session/{id}/prompt` envía `{text}` (sin modelo/agente/parts) y `409` indica sesión ocupada. Las rutas de sesión van por id; los endpoints con ubicación usan el deepObject `location[directory]=<ruta absoluta>`.
- **Historial, estado y permisos:** `GET /api/session/{id}/message` devuelve `{data, cursor}` normalizado a texto visible; `GET /api/session/active` alimenta busy/idle; `POST /api/session/{id}/interrupt?resume=false` cancela; los permisos se listan por sesión o por `location` y se responden con `{decision, message?}` (`204`). SSE en `GET /api/event` es global, tolera framing real/envelope/string-data y filtra por sesión.
- **Catálogo:** `GET /api/provider` + `GET /api/model?types=chat` con `location`; filtro estricto (`enabled=true`, `status=active`, `type=chat`, `capabilities.output` contiene `text`), orden del servidor; los modelos beta habilitados quedan ocultos a propósito (nota de UX). Respaldo CLI: `opencode models` en líneas planas (sin flag verbose), alias estáticos y snapshot vacío.
- **CLI:** `opencode run --format json` parsea NDJSON (texto y error de nivel superior); `--continue --session <id>` continúa o crea la sesión si falta; `opencode session list --format json` mapea `updated` de ms a la vista existente. En modo no interactivo el agente auto-rechaza permisos: es una limitación documentada.
- **Base de datos:** lecturas directas SQLite `mode=ro` sobre `session_v2`/`session_message`/`session_part` con unión de filas solo-legacy; nunca se invoca la CLI de base de datos.

**No-goals diferidos:** adaptador multi-versión o soporte v1; descubrimiento/emparejamiento del servicio en segundo plano, contraseña central o auto-adopción del puerto 28894; rollout/canary/telemetría de drift de versión; sondas ampliadas de ubicación/DB en Windows/Linux; rediseño de esquema DB o read-model; auto-aprobación de permisos CLI con `--auto` (y `--thinking`); replay SSE durable/reconstrucción de event-log; adjuntos/files/skills/agents en prompts (solo se envía `text`).

Detalle operativo y de sondas en [`docs/api/engine-validation.md`](docs/api/engine-validation.md) y [`DOCUMENTACION.md`](DOCUMENTACION.md) §6.

## Arquitectura

```text
  APK Android (principal)   (HTTP/SSE) ──┐
  Taller Flet (dev-only)    (HTTP/SSE) ──┼──►  API /v1  ──►  CORE (services/)  ──►  AIBackend  ──►  OpenCode server / CLI
  Telegram (fallback)       (HTTP/SSE) ──┘   api_main.py:                domain · orchestration · persistence
                                             core + guard + engine lifecycle
```

`api_main.py` es el único proceso que construye el núcleo, toma el guard de `sessions.json`, posee el ciclo de vida del motor y escribe sesiones. `bot.py` (Telegram, fallback) y `flet_app` (APK principal + taller dev-only) son clientes HTTP/SSE delgados; el bot usa un token por chat y pumps SSE para recibir turnos y permisos.

La regla que sostiene todo el diseño es una sola y verificable:

> `services/` nunca importa `telegram`, `flet`, `frontends/`, `handlers/` ni `bot.py`.

No es una convención: `tests/test_core_isolation_boundary.py` importa cada módulo del núcleo en un subproceso y verifica que Telegram y Flet no entren en `sys.modules`; después inspecciona estáticamente `services/**` en busca de importaciones prohibidas. Cualquier intento futuro de «importar telegram en el núcleo» hace fallar la suite de pruebas.

### Tres capas

| Capa | Vive en | Responsabilidad | Puede importar |
|---|---|---|---|
| Núcleo | `services/`, `core_config.py`, `formatting/`, `opencode/`, `persistence/` | Dominio, orquestación, persistencia y contratos | stdlib + `core_config` |
| Frontends | `flet_app/` (APK + taller), `frontends/telegram/` (fallback), `handlers/`, `bot.py` | Transporte, UI, autenticación y clientes del contrato | `gateway/*`, DTOs y su propio frontend; `bot.py` no importa el núcleo ni `api.*` |
| API | `api/`, `api_main.py` | Expone el núcleo sobre HTTP/SSE (`/v1`) y es dueño único del core/guard/motor | el núcleo |

`contracts/` es el leaf de DTOs compartidos: `api/schemas.py` y `gateway/dto.py` lo re-exportan con identidad única.

### Puertos

| Puerto | Contrato | Telegram | Flet (APK + taller) |
|---|---|---|---|
| `ChatView` + `CoreStrings` | `services/chat_view.py` | `frontends/telegram/chat_view.py` | `flet_app/flet_chat_view.py` |
| `PermissionPort` / `PermissionPresenter` | `services/permissions.py` | `TelegramPermissionConsumer` por SSE (sin presenter en el core) | `flet_app/flet_permission_presenter.py` |
| `AIBackend` | `services/ai_backend.py` | Backend OpenCode server / CLI | el mismo |
| `FrontendGate` | `services/frontend_gate.py` | `TelegramGate` (allow-list) | `AllowAllGate` |
| `ConversationKey` | `services/conversation.py` | `telegram:{chat_id}` (fijada por token de chat) | `api:{client_id}` (pairing; `flet:local` legado) |

`api_main.py` es el punto de composición del servidor: es el único proceso que construye `CoreStack` (`build_prompt_stack()`), adquiere `SingleProcessGuard` y posee el ciclo de vida del servidor OpenCode; además es el único escritor de `sessions.json`. `bot.py` es un cliente HTTP/SSE puro con un `HttpGateway` por chat (`API_BASE_URL` + token del chat) y pumps SSE para turnos y permisos; `flet_app` (APK y taller) también es cliente HTTP/SSE. Ninguno de los dos construye el núcleo. `InProcessGateway` queda para pruebas, herramientas internas y rollback. El núcleo nunca sabe que alguno de esos clientes existe.

El razonamiento de diseño, las alternativas descartadas y la migración de `sessions.json` están documentados en:

- [ADR 0001 — Frontend-agnostic core](docs/adr/0001-frontend-agnostic-core.md)
- [ADR 0002 — Opaque conversation key](docs/adr/0002-conversation-key.md)
- [ADR 0003 — Producto APK-first, taller dev y fallback Telegram](docs/adr/0003-apk-first-workshop-telegram.md)

## Stack

- **Python 3.13** (`requires-python >= 3.11` declarado; la CI cubre de 3.11 a 3.13)
- **python-telegram-bot 21+** para el transporte de Telegram (fallback sin VPS)
- **Flet 1.0.3** para la UI compartida: la construye como **APK Android** (producto principal, extra `[gui]`) y la ejecuta como **taller dev-only** en escritorio/web (extra `[workshop]`); cliente HTTP/SSE de la API
- **FastAPI + uvicorn** para la API HTTP/SSE (`/v1`)
- **httpx** para el cliente HTTP/SSE (API y OpenCode)
- **SQLite** de solo lectura directa para sesiones e historial (`session_v2`/`session_message`/`session_part`, con unión de filas solo-legacy); sin CLI de base de datos
- **pytest + pytest-asyncio** para las pruebas, **mypy --strict** para los tipos y **ruff** para lint/formato
- **OpenCode** como backend del agente (modo servidor por defecto, CLI como rollback)

## Estrategia de pruebas (pirámide)

La suite se organiza en capas verificables mediante marcadores de pytest
registrados en `pyproject.toml`. Cada test tiene exactamente una categoría
(`unit`, `component`, `integration`, `architecture`, `static` o `e2e`) y puede
llevar además el marcador ortogonal `slow`. El auto-clasificador vive en
`tests/conftest.py` (default por ruta) y los overrides rastreados por
comportamiento en `tests/pyramid_classification.py`.

| Capa | Qué cubre | Cantidad actual |
|---|---|---:|
| `unit` | Unidad aislada con colaboradores hand-faked | 1342 |
| `component` | UI/API/controlador con fakes | 541 |
| `integration` | Dos o más colaboradores reales cruzando un seam (store/DB/API/gateway/loopback) | 480 |
| `architecture` | Guardrails de frontera/imports con intérprete Python fresco | 56 |
| `static` | Chequeos AST/fuente/import-scan sin proceso | 78 |
| `e2e` | Arnés del motor opt-in (`RUN_ENGINE_HARNESS=1`) | 4 |

Total recolectado: **2,501 tests** (conductuales `B = 2,363`; guardrails
`G = 134`; e2e `E = 4`). Reparto conductual: `unit` 56.79 % (PASS, guía 50–65 %),
`component` 22.89 % (PASS, guía 15–25 %), `integration`
20.31 % (PASS, guía 15–25 %); gate duro `unit + component` 79.69 % (PASS,
≥75 %); guardrails `G/T` 5.36 % (WARN, objetivo ≤5 %, warning 5–8 %, bloqueo
>8 %); e2e `E/T` 0.16 % (PASS, objetivo ≤2 %, bloqueo >2 %).

### Comandos

```bash
# Fast oficial (sin subproceso, red/socket ni motor real)
pytest tests/ -m "not slow and not integration and not architecture and not e2e"

# Por tier
pytest tests/ -m integration
pytest tests/ -m architecture

# E2E opt-in (omitido por defecto)
RUN_ENGINE_HARNESS=1 pytest tests/e2e -m e2e --timeout=0

# Suite completa no-e2e (default)
pytest -q --timeout=120
```

En Windows usa `.venv\Scripts\python.exe -m pytest ...`. `pytest-timeout==2.4.0`
está en el extra `dev`; CI ejecuta con `--timeout=120` (e2e con `--timeout=0`).

### Presupuestos (local Windows)

| Subset | Presupuesto |
|---|---:|
| `fast` | ≤ 90 s (stretch 60 s) |
| `integration` | ≤ 120 s |
| `architecture` | ≤ 60 s |
| Full secuencial (`fast + integration + architecture`) | ≤ 270 s |
| CI wall-clock por PR | ≤ 3 min |

Ningún test conductual del subset `fast` debe superar 1 s; los tests >1 s no
optimizados se marcan `slow` (excluido del fast). El guard estático
`tests/test_pyramid_metrics.py` está exento de la regla de 1 s y tiene objetivo
≤ 2 s.

### CI y nightly

`.github/workflows/ci.yml` define los jobs `fast` (Python 3.12: ruff,
`mypy . --strict` y subset fast), `integration` (3.12), `architecture` (3.12) y
la matriz `test` con `[3.11, 3.13]` para la suite completa no-e2e; los jobs de
tier usan `--durations=25` y cache de pip; todos instalan con las constraints
fijadas `requirements.txt` generadas desde `uv.lock` (`pip install -e
".[dev,gui]" -c requirements.txt`) y las actions están fijadas por SHA completo.
Hay jobs no requeridos `coverage` (3.12, extra `nightly`) con
`--cov-fail-under=90` y artefacto `coverage-xml-pr` (línea base local ~93.6 %) y
`package` (smoke del wheel con el backend fijado y verificación de contenido).
Los required checks del ruleset son `fast`, `integration`, `architecture`,
`test (3.11)` y `test (3.13)` (`test (3.12)` queda cubierto por los tres tier
jobs; `strict=false`, bypass de admin). CI **no** ejecuta `flet build
apk`/`aab` (ni Flutter/Android SDK); el build del APK es manual con el checklist
de [docs/flet-apk.md](docs/flet-apk.md).

`.github/workflows/nightly.yml` ejecuta `e2e` con `RUN_ENGINE_HARNESS=1` y
`API_ENGINE_CAPACITY_PATH` temporal (con skip explícito si `tests/e2e` no
existe), y `coverage` con umbral 90 (`pytest-cov==6.0.0` en el extra `nightly`).
`.github/workflows/codeql.yml` (CodeQL Python, `build-mode: none`) y
`.github/workflows/security.yml` (`pip-audit --requirement requirements.txt`)
son checks de seguridad separados y no requeridos; Dependabot cubre pip y
GitHub Actions. `scripts/test_metrics.py` (`--collect-only`, proporciones,
`--durations`, `--check`) es una herramienta de desarrollo/verificación local, no
un gate de CI; el guard `tests/test_pyramid_metrics.py` sí corre dentro de
`fast`.

### Hermeticidad y calidad

- `tests/seam_support.py` provee `clean_env` (allowlist) y sondas batch con
  dotenv no-op en hijos de prueba; el default suite no depende de `.env` ni usa
  motor o red reales.
- Los tests usan fixtures `tmp_path`; no hay rutas fijas de sesiones.
- La caracterización quedó en **96 tests** de 100 originales: 4 duplicados
  exactos retirados con inventario 1:1 y tiers preservados.
- Gobernanza y reglas: [docs/governance.md](docs/governance.md). Índice de
  documentación: [docs/README.md](docs/README.md). Los seis resúmenes `.md` de
  `docs/pyramid-audit/` están versionados; los datos generados `.txt`/`.tsv`
  están ignorados por git.

Instalación de desarrollo: `pip install -e ".[dev,workshop]"` (incluye CLI y
desktop/web para el taller Flet dev-only); para solo empaquetar/ejecutar la UI
compartida como APK, `pip install -e ".[dev,gui]"`. Para nightly,
`pip install -e ".[dev,workshop,nightly]"`.

## Inicio rápido

**Requisitos previos:** Python 3.11+ (3.13 recomendado para el build del APK), Node.js y la CLI de OpenCode (`npm install -g opencode-ai`). Para el APK: Flutter 3.44.8, JDK 17 y Android SDK (solo para el build manual local). Para Telegram (fallback): un token de bot de [@BotFather](https://t.me/BotFather) y tu chat id (`scripts/get_chat_id.py`).

Usa el intérprete del entorno virtual en cada comando: `.venv\Scripts\python.exe` en Windows y `.venv/bin/python` en POSIX.

### POSIX

```bash
git clone https://github.com/JosedeJesusAndrade/Sdd-Orchestrator-Bot.git
cd Sdd-Orchestrator-Bot

python3 -m venv .venv
source .venv/bin/activate
.venv/bin/python -m pip install -e ".[dev,workshop]"

cp .env.example .env          # then fill in OPENCODE_PASSWORD, API_BASE_URL, …

.venv/bin/python api_main.py            # API HTTP/SSE (dueño de core/guard/motor)
# APK Android (principal): .venv/bin/flet build apk --split-per-abi --python-version 3.13
# Taller dev-only:         FLET_APP_RUNTIME=workshop .venv/bin/flet run flet_app/main.py
# Telegram (fallback):     .venv/bin/python scripts/provision_chat_token.py issue 123456789
#                          .venv/bin/python bot.py
.venv/bin/python -m pytest              # test suite
```

### Windows (PowerShell)

```powershell
git clone https://github.com/JosedeJesusAndrade/Sdd-Orchestrator-Bot.git
cd Sdd-Orchestrator-Bot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install -e ".[dev,workshop]"

Copy-Item .env.example .env   # then fill in OPENCODE_PASSWORD, API_BASE_URL, …

.\.venv\Scripts\python.exe api_main.py           # API HTTP/SSE (dueño de core/guard/motor)
# APK Android (principal): .\.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13
# Taller dev-only:         .\run_workshop.bat
# Telegram (fallback):     .\.venv\Scripts\python.exe scripts\provision_chat_token.py issue 123456789
#                          .\.venv\Scripts\python.exe bot.py  (o .\launcher.bat / .\run_bot.bat)
.\.venv\Scripts\python.exe -m pytest             # test suite
```

El extra `dev` incluye `pytest-timeout==2.4.0`; `gui` instala `flet==1.0.3` y
`workshop` (`flet[cli,desktop,web]==1.0.3`) añade el CLI/desktop/web del taller
dev-only. Para el job nocturno de cobertura existe el extra `nightly`:
`pip install -e ".[dev,workshop,nightly]"` añade `pytest-cov==6.0.0`. El modo
servidor requiere `OPENCODE_PASSWORD` (autenticación básica; fallback heredado `OPENCODE_SERVER_PASSWORD`); define
`OPENCODE_BACKEND=cli` para ejecutar sin ella. Todas las variables están
documentadas en [`.env.example`](.env.example) y en [DOCUMENTACION.md](DOCUMENTACION.md) §3.

`api_main.py` siempre sirve `/v1` y es dueño del núcleo, del guard y del motor; `API_ENABLED=1` es un flag de readiness que se refleja en `GET /v1/ready` (`api_enabled`). El APK y el taller Flet son clientes HTTP/SSE de esa API; Telegram es el fallback. Para levantar todo en tu equipo sin servidor dedicado, consulta [Quickstart sin VPS](#quickstart-sin-vps).

## Quickstart sin VPS

Esta guía levanta el proyecto en tu equipo (Windows o POSIX), sin servidor dedicado. La API `/v1` es el producto; el APK Android es la interfaz principal, el taller Flet es dev-only y Telegram es el fallback.

### 1. Requisitos

- Python 3.11+ y un entorno virtual (`.venv`). Para el build del APK: Python 3.13, Flutter 3.44.8, JDK 17 y Android SDK.
- Dependencias instaladas. Con `pyproject.toml`:

  ```powershell
  .\.venv\Scripts\python.exe -m pip install -e ".[dev,workshop]"
  ```

  Alternativa con las versiones fijadas del repositorio: `pip install -r requirements.txt` (constraints generadas desde `uv.lock`; para instalar el paquete en editable usa `pip install -e ".[dev,workshop]" -c requirements.txt`). El extra `[workshop]` añade CLI/desktop/web de Flet para el taller dev-only; `[gui]` instala `flet==1.0.3` para la UI compartida/APK.
- El motor **OpenCode** disponible en `127.0.0.1:4096`. En modo `server` (default) exige `OPENCODE_PASSWORD` (fallback heredado `OPENCODE_SERVER_PASSWORD`); usa `OPENCODE_BACKEND=cli` para ejecutar sin Basic auth.

### 2. Modo local (API-only)

1. En `.env`, apunta los clientes al bind loopback y marca la API como habilitada en readiness:

   ```dotenv
   API_ENABLED=1
   API_BASE_URL=http://127.0.0.1:8000
   ```

   Defaults: `API_HOST=127.0.0.1`, `API_PORT=8000`. `api_main.py` sirve `/v1` aunque `API_ENABLED` esté en `0`; el flag solo afecta `/v1/ready.api_enabled`.
2. Arranca **solo** la API (dueño del core, guard y motor; sin bot de Telegram ni polling):

   ```powershell
   .\.venv\Scripts\python.exe api_main.py
   ```
3. Verifica el liveness (ruta abierta, sin token):

   ```powershell
   curl.exe -s http://127.0.0.1:8000/v1/health
   # {"status":"ok","uptime":...,"version":"..."}
   ```

`api_main.py` es el único escritor de `sessions.json` y el único proceso que adquiere el guard; `bot.py` (fallback) y el APK/taller Flet son clientes HTTP/SSE y pueden ejecutarse en paralelo contra la misma API (`API_BASE_URL`). Si el bot arranca sin API disponible, espera con backoff acotado y falla con un mensaje claro.

### 3. APK Android (interfaz principal)

El producto se distribuye como **APK Android**. El build es **manual** (no corre en CI) y requiere Flutter 3.44.8, JDK 17 y Android SDK; ver la guía completa en [docs/flet-apk.md](docs/flet-apk.md) (prerrequisitos, config `[tool.flet]`, excludes, TLS/cleartext, firma y checklist de dispositivo):

```powershell
.\.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13
# AAB para publicación:
.\.venv\Scripts\flet.exe build aab --python-version 3.13
```

En el dispositivo, abre la app e ingresa la URL de la API (solo `https://`) y el
código de emparejamiento entregado por el operador; el APK canjea el código con
`POST /v1/pairing/exchange`, guarda URL/token/estado bajo `FLET_APP_STORAGE_DATA`
y permite editar la URL o re-emparejar desde **Ajustes**. Nunca llama
`POST /v1/pairing/code` desde el dispositivo (esa ruta es solo loopback del
host). Para release, firma con un keystore externo al repo
(`--android-signing-key-*`/`FLET_ANDROID_SIGNING_*`) y verifica el manifest
(`allowBackup="false"`, sin cleartext, permisos mínimos) y `app.zip` según el
checklist de [docs/flet-apk.md](docs/flet-apk.md).

### 4. Taller de desarrollo Flet (dev-only)

El taller usa el **mismo `flet_app`** que el APK, sin fork, y sirve solo para
desarrollar y validar contra `/v1`. En Windows se lanza con `run_workshop.bat`
(define `FLET_APP_RUNTIME=workshop`); en POSIX o manualmente:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,workshop]"
.\run_workshop.bat
# Equivalente manual: $env:FLET_APP_RUNTIME="workshop"; .\.venv\Scripts\flet.exe run flet_app/main.py
```

En el taller se conserva `.env`/loopback y el pairing de desarrollo usa
`API_BASE_URL` o el default loopback del taller, con el token en
`data/flet_client.json`. `flet run` es un flujo **solo de taller**: sin
`FLET_APP_RUNTIME=workshop` y con variables de storage la app cae en modo APK
(fail-closed).

### 5. Telegram (fallback sin VPS)

Telegram es el **fallback opcional y gratuito** cuando no hay APK ni VPS: es un
**cliente HTTP/SSE** de la API y no requiere un host dedicado. Corre como
proceso separado (`bot.py`) en paralelo con `api_main.py`; no arranca ni
supervisa el motor, no adquiere el guard y no escribe `sessions.json`.

1. Con la API corriendo en loopback, provisiona un token por chat autorizado (el secreto se devuelve una sola vez):

   ```powershell
   .\.venv\Scripts\python.exe scripts\provision_chat_token.py issue 123456789
   # {"token":"<bearer>","client_id":"...","identity":"telegram:123456789"}
   ```

   El CLI persiste el token automáticamente en `data/telegram_tokens.json` (escritura atómica de `ChatTokenStore`; no lo subas al repo). Usa `--no-persist`/`--print-only` para no guardarlo o `--tokens-path` para otra ruta, y reinicia el bot después de provisionar. Si un chat no tiene token, el bot responde con este mismo comando y registra `telegram_token_missing_user_notified` sin dejar de atender `/help` y `/start`. Para revocar el token de un chat: `scripts\provision_chat_token.py revoke <client_id>` (también elimina la entrada local correspondiente).
2. Arranca el bot (en Windows, `launcher.bat` arranca ambos procesos y reinicia solo el bot cuando `/update` termina con código 42; `run_bot.bat` es el arranque manual de ambos):

   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

La identidad de cada chat es `telegram:{chat_id}` (fijada por su token; los headers de delegación se ignoran) y `ALLOWED_CHAT_IDS` sigue siendo obligatoria. `/update` reinicia solo el proceso bot; la API y el motor siguen activos.

### 6. Acceso remoto y pairing SIN VPS

Desde un teléfono, `127.0.0.1` apunta al propio teléfono, no a tu equipo. Expón la API con una tunelización o red privada y configura el APK (o el taller) con la URL HTTPS:
- **Cloudflare Tunnel**, **ngrok** o **Tailscale** son opciones gratuitas de túnel/VPN. Elige según tu caso; esta guía no las avala.
- Configura la URL en el **onboarding/Ajustes** del APK con la URL HTTPS del túnel (o `API_BASE_URL` en el taller), por ejemplo `https://mi-tunel.example.com`.
- En el equipo, genera el código de pairing (solo loopback):

  ```powershell
  curl.exe -s -X POST http://127.0.0.1:8000/v1/pairing/code
  # {"code":"a1b2c3","expires_in":300}
  ```
- Canjéalo por un token: el APK lo hace in-app en el onboarding (`POST /v1/pairing/exchange`); manualmente:

  ```powershell
  curl.exe -s -X POST https://mi-tunel.example.com/v1/pairing/exchange -H "Content-Type: application/json" -d "{\"code\":\"a1b2c3\"}"
  # {"token":"<bearer>","client_id":"4f9a2c1b7e03"}
  ```

El flujo completo está en [docs/api/pairing.md](docs/api/pairing.md) y el despliegue con TLS en [docs/api/tls-reverse-proxy.md](docs/api/tls-reverse-proxy.md). El APK es exchange-only en dispositivo (identidad `api:{client_id}`); el taller dev-only puede usar `/v1/pairing/code` solo en loopback; los tokens de Telegram se provisionan por loopback (§5) con `/v1/admin/chat-tokens`.

### 7. Seguridad

- La API bindea **loopback** por defecto (`API_HOST=127.0.0.1`); el TLS termina en un reverse proxy o túnel. El APK exige `https://` y rechaza `http://`/loopback; el cleartext solo se documenta para builds dev-only, nunca producción.
- `POST /v1/pairing/code`, `POST /v1/pairing/revoke`, `POST /v1/admin/chat-tokens` y `DELETE /v1/admin/chat-tokens/{client_id}` solo se permiten desde loopback/admin.
- Los tokens se persisten solo como hash (`sha256`) en SQLite; el token plano se muestra una sola vez. Los tokens de chat viven en `data/telegram_tokens.json` (escritura atómica; en POSIX modo `0600`, en Windows endurecimiento best-effort sujeto a ACL); no commitees ese archivo. El APK guarda token/URL/estado solo bajo `FLET_APP_STORAGE_DATA`, nunca en el bundle.
- Mantén `.env` fuera de git (contiene secretos); rota el token y la password. No versiones keystores (`*.jks`, `*.keystore`, `*.p12`) ni artefactos `build/`.
- No publiques `/metrics` hacia Internet.

### 8. Límites de concurrencia

- `API_MAX_CONCURRENT_TURNS` (default `3`, rango `1-8`): techo **global del proceso**, compartido por Telegram, API y la UI Flet (APK/taller).
- `API_PER_CLIENT_MAX_CONCURRENT_TURNS` (opcional, apagado por defecto): sub-cap por cliente.
- `API_ENGINE_CAPACITY_PATH`: veredicto de capacidad del motor que **capa** el límite si el motor sostuvo menos.
- Al exceder el límite, la API responde `409` con `reason` `session_busy` o `concurrency_limit` y `Retry-After`; no hay cola ni reintento automático.

## Estado del proyecto

- ✅ **2,495 pruebas aprobadas** de **2,501 recolectadas** (6 omitidas por defecto: incluye 4 e2e opt-in y 2 pruebas exclusivas de POSIX)
- ✅ **mypy --strict:** 0 errores en 443 archivos
- ✅ **ruff:** lint y formato limpios
- ✅ **3 cambios SDD archivados:** `core-isolation` (núcleo agnóstico del frontend + ADR), `flet-data-layer` (servicios, DTO y controladores headless), `flet-ui` (shell móvil centrado en el chat, panel, explorador, modo de edición y selector de modelo)

Este es un proyecto personal mantenido por un solo autor. Tiene forma de producción (servidor supervisado, límite de arquitectura impuesto y tipado estricto), pero está hecho para el flujo de trabajo de un único operador.

## Documentación

- [docs/README.md](docs/README.md) — índice de documentación (fuente, operación, ADRs, auditorías y artefactos locales ignorados)
- [DOCUMENTACION.md](DOCUMENTACION.md) — referencia técnica detallada: arquitectura, configuración, sesiones, backends, permisos, pruebas y resolución de problemas
- [docs/flet-apk.md](docs/flet-apk.md) — build manual del APK principal, almacenamiento, TLS, onboarding/Ajustes, firma y checklist de dispositivo
- [docs/adr/](docs/adr/) — registros de decisiones de arquitectura (ADR) con contexto, alternativas y consecuencias
- [docs/api/](docs/api/) — contrato `/v1`, pairing, TLS/reverse proxy y validación del engine
- [docs/governance.md](docs/governance.md) — ruleset, CI, presupuestos y bandas de la pirámide de tests
- [docs/operations/](docs/operations/) — runbooks de backup/restore, rotación de secretos, respuesta a incidentes, threat model y release
- [docs/pyramid-audit/](docs/pyramid-audit/) — resúmenes de auditoría de la pirámide (los `.txt`/`.tsv` generados están ignorados)
- [CONTRIBUTING.md](CONTRIBUTING.md), [SECURITY.md](SECURITY.md) y [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) — contribución, divulgación responsable y convivencia

## Licencia

Este proyecto se distribuye bajo la GNU General Public License v3.0 o posterior
(`GPL-3.0-or-later`). Ver [LICENSE](LICENSE) (texto canónico GPL-3.0) y
[NOTICE](NOTICE) (copyright y nota del proyecto).

Se eligió el copyleft de la GPLv3 para que cualquier versión derivada del bot permanezca libre y disponible para la comunidad.
