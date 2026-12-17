# Sdd-Orchestrator-Bot

Una **puerta de entrada personal al desarrollo con IA** con la **API HTTP/SSE `/v1` como producto** y un **split físico de dos procesos**: `api_main.py` es el dueño único del núcleo, del guard de `sessions.json` y del ciclo de vida del motor OpenCode; la interfaz Flet, el bot de Telegram y un futuro APK son clientes HTTP/SSE del mismo contrato `GatewayClient`. Telegram usa un token por chat fijado a la identidad `telegram:{chat_id}`. **Telegram es un frontend secundario opcional y gratuito**: no requiere un servidor dedicado, y la API puede ejecutarse sola con `api_main.py`.

![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![Tests](https://img.shields.io/badge/tests-2004%20passing-brightgreen)
![mypy](https://img.shields.io/badge/mypy-strict-2A6DB2)
![ruff](https://img.shields.io/badge/ruff-clean-261230?logo=ruff&logoColor=white)
![License: GPL-3.0](https://img.shields.io/badge/License-GPLv3-blue)

## Qué es

El producto es la **API `/v1`**: un contrato HTTP/SSE único sobre el núcleo (`CoreStack`) que gestiona sesiones, prompts, permisos y concurrencia del agente. Cada cliente —la interfaz Flet, Telegram y un eventual APK— habla con esa superficie a través de `GatewayClient`: Flet y Telegram por HTTP/SSE (`HttpGateway`) con bearer token; Telegram usa un token por chat fijado a `telegram:{chat_id}`. `InProcessGateway` se conserva solo para pruebas, herramientas internas y rollback. No hay lógica de negocio duplicada por frontend.

El diseño es **agnóstico del frontend**. Toda la lógica de negocio vive en un núcleo puro en `services/`; la API (`api/`), Telegram (`frontends/telegram/`, `handlers/`, `bot.py`) y la interfaz Flet (`flet_app/`) son adaptadores delgados sobre ese núcleo. El proceso `api_main.py` es el único que llama a `build_prompt_stack()` y construye el grafo compartido; los clientes solo consumen `/v1`. Cambiar o añadir un frontend —o el backend de IA detrás del puerto `AIBackend`— nunca toca el dominio.

Telegram es **opcional**: si no quieres mantener un bot, la API corre sola con `api_main.py` y cualquier cliente se conecta por HTTP. Consulta [Quickstart sin VPS](#quickstart-sin-vps) para levantar todo en local, sin servidor dedicado.

Hoy el único backend de agente implementado y funcional es **OpenCode** (servidor HTTP por defecto, CLI como rollback). El puerto `AIBackend` es el punto de extensión previsto para **adaptadores futuros (Codex, Claude Code, …), que están en desarrollo** y todavía no forman parte de las funcionalidades disponibles.

### Telegram de un vistazo (frontend opcional)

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

- **Chat con streaming en vivo y Markdown legible.** Telegram renderiza MarkdownV2 con un fallback automático a texto plano y división de mensajes largos; la interfaz Flet muestra una cola animada del asistente. Transcripción opcional de notas de voz (Whisper) cuando `OPENAI_API_KEY` está definida.
- **Sesiones: cambiar, recientes, nueva.** Sesiones con nombre por conversación, agrupadas por recencia en el panel, con directorios de trabajo por sesión. El estado se persiste y es seguro entre hilos.
- **Permisos interactivos en ambos frontends.** Una `ask` del agente se convierte en botones en línea en Telegram o en un diálogo modal en Flet. La espera humana no tiene límite por defecto y no consume el timeout del prompt.
- **Explorador de directorios.** Navega, crea, renombra, elimina y selecciona directorios de trabajo desde una vista de migas de pan, además de las cinco carpetas más recientes por conversación, con protección mediante un perímetro del directorio home y comprobaciones de escape por symlink.
- **Modo de edición.** Renombra en línea los títulos de las sesiones vinculadas al bot desde el panel; si algo falla, el modo de edición permanece activo para que puedas reintentar.
- **Selector de modelo respaldado por el catálogo real.** El selector lee la lista `providers` en vivo del agente y muestra solo los modelos que el agente puede ejecutar, agrupados por proveedor, con el modelo activo de la conversación marcado.
- **Ciclo de vida del servidor con un supervisor.** El proceso API (`api_main.py`) adopta un `opencode serve` saludable o lanza el suyo propio, espera en `/global/health` y lo supervisa; al apagarse solo detiene las instancias que él mismo inició. El bot ya no arranca ni supervisa el motor.
- **Una API, varios clientes.** La API `/v1` es el producto; la interfaz Flet 1.0.3 y Telegram son clientes HTTP/SSE. Todos comparten el mismo contrato `GatewayClient` y el mismo núcleo en `api_main.py`.

## Arquitectura

```text
  Flet GUI   (HTTP/SSE) ──┐
  APK futuro (HTTP/SSE) ──┼──►  API /v1  ──►  CORE (services/)  ──►  AIBackend  ──►  OpenCode server / CLI
  Telegram   (HTTP/SSE) ──┘   api_main.py:                domain · orchestration · persistence
                              core + guard + engine lifecycle
```

`api_main.py` es el único proceso que construye el núcleo, toma el guard de `sessions.json`, posee el ciclo de vida del motor y escribe sesiones. `bot.py` (Telegram) y `flet_app/main.py` son clientes HTTP/SSE delgados; el bot usa un token por chat y pumps SSE para recibir turnos y permisos.

La regla que sostiene todo el diseño es una sola y verificable:

> `services/` nunca importa `telegram`, `flet`, `frontends/`, `handlers/` ni `bot.py`.

No es una convención: `tests/test_core_isolation_boundary.py` importa cada módulo del núcleo en un subproceso y verifica que Telegram y Flet no entren en `sys.modules`; después inspecciona estáticamente `services/**` en busca de importaciones prohibidas. Cualquier intento futuro de «importar telegram en el núcleo» hace fallar la suite de pruebas.

### Tres capas

| Capa | Vive en | Responsabilidad | Puede importar |
|---|---|---|---|
| Núcleo | `services/`, `core_config.py`, `formatting/`, `opencode/`, `persistence/` | Dominio, orquestación, persistencia y contratos | stdlib + `core_config` |
| Frontends | `frontends/telegram/`, `flet_app/`, `handlers/`, `bot.py` | Transporte, UI, autenticación y clientes del contrato | `gateway/*`, DTOs y su propio frontend; `bot.py` no importa el núcleo ni `api.*` |
| API | `api/`, `api_main.py` | Expone el núcleo sobre HTTP/SSE (`/v1`) y es dueño único del core/guard/motor | el núcleo |

### Puertos

| Puerto | Contrato | Telegram | Flet |
|---|---|---|---|
| `ChatView` + `CoreStrings` | `services/chat_view.py` | `frontends/telegram/chat_view.py` | `flet_app/flet_chat_view.py` |
| `PermissionPort` / `PermissionPresenter` | `services/permissions.py` | `TelegramPermissionConsumer` por SSE (sin presenter en el core) | `flet_app/flet_permission_presenter.py` |
| `AIBackend` | `services/ai_backend.py` | Backend OpenCode server / CLI | el mismo |
| `FrontendGate` | `services/frontend_gate.py` | `TelegramGate` (allow-list) | `AllowAllGate` |
| `ConversationKey` | `services/conversation.py` | `telegram:{chat_id}` (fijada por token de chat) | `api:{client_id}` (pairing; `flet:local` legado) |

`api_main.py` es el punto de composición del servidor: es el único proceso que construye `CoreStack` (`build_prompt_stack()`), adquiere `SingleProcessGuard` y posee el ciclo de vida del servidor OpenCode; además es el único escritor de `sessions.json`. `bot.py` es un cliente HTTP/SSE puro con un `HttpGateway` por chat (`API_BASE_URL` + token del chat) y pumps SSE para turnos y permisos; `flet_app/main.py` también es cliente HTTP/SSE. Ninguno de los dos construye el núcleo. `InProcessGateway` queda para pruebas, herramientas internas y rollback. El núcleo nunca sabe que alguno de esos clientes existe.

El razonamiento de diseño, las alternativas descartadas y la migración de `sessions.json` están documentados en:

- [ADR 0001 — Frontend-agnostic core](docs/adr/0001-frontend-agnostic-core.md)
- [ADR 0002 — Opaque conversation key](docs/adr/0002-conversation-key.md)

## Stack

- **Python 3.13** (`requires-python >= 3.11` declarado; la CI cubre de 3.11 a 3.13)
- **python-telegram-bot 21+** para el transporte de Telegram
- **Flet 1.0.3** para la interfaz móvil, cliente HTTP/SSE de la API (extra `[gui]`)
- **FastAPI + uvicorn** para la API HTTP/SSE (`/v1`)
- **httpx** para el cliente HTTP/SSE (API y OpenCode)
- **SQLite** para lecturas de sesión rápidas y de solo lectura directamente desde `opencode.db` (con fallback a la CLI)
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
| `unit` | Unidad aislada con colaboradores hand-faked | 959 |
| `component` | UI/API/controlador con fakes | 487 |
| `integration` | Dos o más colaboradores reales cruzando un seam (store/DB/API/gateway/loopback) | 466 |
| `architecture` | Guardrails de frontera/imports con intérprete Python fresco | 44 |
| `static` | Chequeos AST/fuente/import-scan sin proceso | 50 |
| `e2e` | Arnés del motor opt-in (`RUN_ENGINE_HARNESS=1`) | 4 |

Total recolectado: **2,010 tests** (conductuales `B = 1,912`; guardrails
`G = 94`; e2e `E = 4`). Reparto conductual: `unit` 50.16 % (PASS, guía 50–65 %),
`component` 25.47 % (WARN de guía, >25 %, no bloqueante), `integration`
24.37 % (PASS, guía 15–25 %); gate duro `unit + component` 75.63 % (PASS,
≥75 %); guardrails `G/T` 4.68 % (PASS, objetivo ≤5 %, warning 5–8 %, bloqueo
>8 %); e2e `E/T` 0.20 % (PASS, objetivo ≤2 %, bloqueo >2 %).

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
tier usan `--durations=25` y cache de pip. Los required checks del ruleset son
`fast`, `integration`, `architecture`, `test (3.11)` y `test (3.13)`
(`test (3.12)` queda cubierto por los tres tier jobs; `strict=false`, bypass
de admin).

`.github/workflows/nightly.yml` ejecuta `e2e` con `RUN_ENGINE_HARNESS=1` y
`API_ENGINE_CAPACITY_PATH` temporal (con skip explícito si `tests/e2e` no
existe), y `coverage` en modo report-only sin umbral (`pytest-cov==6.0.0` en el
extra `nightly`). `scripts/test_metrics.py` (`--collect-only`, proporciones,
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
- Gobernanza y reglas: [docs/governance.md](docs/governance.md). Los inventarios
  de auditoría en `docs/pyramid-audit/` son material personal local (ignorado por
  git).

Instalación de desarrollo: `pip install -e ".[dev,gui]"`; para nightly,
`pip install -e ".[dev,gui,nightly]"`.

## Inicio rápido

**Requisitos previos:** Python 3.11+, Node.js y la CLI de OpenCode (`npm install -g opencode-ai`), un token de bot de Telegram de [@BotFather](https://t.me/BotFather) y tu chat id (ejecuta `get_chat_id.py`). La aplicación Flet necesita el extra `gui`.

Usa el intérprete del entorno virtual en cada comando: `.venv\Scripts\python.exe` en Windows y `.venv/bin/python` en POSIX.

### POSIX

```bash
git clone https://github.com/JosedeJesusAndrade/Sdd-Orchestrator-Bot.git
cd Sdd-Orchestrator-Bot

python3 -m venv .venv
source .venv/bin/activate
.venv/bin/python -m pip install -e ".[dev,gui]"

cp .env.example .env          # then fill in TELEGRAM_BOT_TOKEN, ALLOWED_CHAT_IDS, …

.venv/bin/python api_main.py            # API HTTP/SSE (dueño de core/guard/motor)
.venv/bin/python scripts/provision_chat_token.py issue 123456789  # token por chat (opcional)
.venv/bin/python bot.py                 # Telegram bot (cliente HTTP/SSE, opcional)
.venv/bin/flet run flet_app/main.py     # Flet GUI (cliente de la API)
.venv/bin/python -m pytest              # test suite
```

### Windows (PowerShell)

```powershell
git clone https://github.com/JosedeJesusAndrade/Sdd-Orchestrator-Bot.git
cd Sdd-Orchestrator-Bot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
.\.venv\Scripts\python.exe -m pip install -e ".[dev,gui]"

Copy-Item .env.example .env   # then fill in TELEGRAM_BOT_TOKEN, ALLOWED_CHAT_IDS, …

.\.venv\Scripts\python.exe api_main.py           # API HTTP/SSE (dueño de core/guard/motor)
.\.venv\Scripts\python.exe scripts\provision_chat_token.py issue 123456789  # token por chat (opcional)
.\.venv\Scripts\python.exe bot.py                # Telegram bot (cliente HTTP/SSE, opcional)
.\.venv\Scripts\flet.exe run flet_app/main.py    # Flet GUI (cliente de la API)
.\.venv\Scripts\python.exe -m pytest             # test suite
```

El comando recomendado es `pip install -e ".[dev,gui]"` (herramientas de desarrollo y aplicación Flet); el extra `dev` incluye `pytest-timeout==2.4.0`. Para el job nocturno de cobertura existe el extra `nightly`: `pip install -e ".[dev,gui,nightly]"` añade `pytest-cov==6.0.0`. El modo servidor también requiere `OPENCODE_SERVER_PASSWORD` (autenticación básica); define `OPENCODE_BACKEND=cli` para ejecutar sin ella. Todas las variables están documentadas en [`.env.example`](.env.example) y en [DOCUMENTACION.md](DOCUMENTACION.md) §3.

`api_main.py` siempre sirve `/v1` y es dueño del núcleo, del guard y del motor; `API_ENABLED=1` es un flag de readiness que se refleja en `GET /v1/ready` (`api_enabled`). Flet y Telegram son clientes HTTP/SSE de esa API. Para levantar todo en tu equipo sin servidor dedicado, consulta [Quickstart sin VPS](#quickstart-sin-vps).

## Quickstart sin VPS

Esta guía levanta el proyecto en tu equipo (Windows o POSIX), sin servidor dedicado. La API `/v1` es el producto; Flet y Telegram son clientes de esa superficie.

### 1. Requisitos

- Python 3.11+ y un entorno virtual (`.venv`).
- Dependencias instaladas. Con `pyproject.toml`:

  ```powershell
  .\.venv\Scripts\python.exe -m pip install -e ".[dev,gui]"
  ```

  Alternativa con las versiones fijadas del repositorio: `pip install -r requirements.txt` (incluye Flet). El extra `[gui]` es necesario para la interfaz Flet.
- El motor **OpenCode** disponible en `127.0.0.1:4096`. En modo `server` (default) exige `OPENCODE_SERVER_PASSWORD`; usa `OPENCODE_BACKEND=cli` para ejecutar sin Basic auth.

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

`api_main.py` es el único escritor de `sessions.json` y el único proceso que adquiere el guard; `bot.py` y Flet son clientes HTTP/SSE y pueden ejecutarse en paralelo contra la misma API (`API_BASE_URL`). Si el bot arranca sin API disponible, espera con backoff acotado y falla con un mensaje claro.

### 3. Frontend Flet

La interfaz Flet es un cliente HTTP/SSE puro (no construye el núcleo). Arranca contra `API_BASE_URL`:

```powershell
.\.venv\Scripts\python.exe -m flet run flet_app/main.py
```

En el primer arranque, Flet pide un código de pairing por loopback y guarda el token en `data/flet_client.json`. Por eso, para un dispositivo remoto, haz el pairing fuera de banda (ver §5).

### 4. Telegram (segundo plano, gratis)

Telegram es un frontend **opcional y gratuito** y un **cliente HTTP/SSE** de la API: no requiere un host dedicado y la API no lo necesita para funcionar. Corre como proceso separado (`bot.py`) en paralelo con `api_main.py`; no arranca ni supervisa el motor, no adquiere el guard y no escribe `sessions.json`.

1. Con la API corriendo en loopback, provisiona un token por chat autorizado (el secreto se devuelve una sola vez):

   ```powershell
   .\.venv\Scripts\python.exe scripts\provision_chat_token.py issue 123456789
   # {"token":"<bearer>","client_id":"...","identity":"telegram:123456789"}
   ```

   El bot guarda el token por chat en `data/telegram_tokens.json` (no lo subas al repo). Para revocar el token de un chat: `scripts\provision_chat_token.py revoke <client_id>`.
2. Arranca el bot (en Windows, `launcher.bat` arranca ambos procesos y reinicia solo el bot cuando `/update` termina con código 42):

   ```powershell
   .\.venv\Scripts\python.exe bot.py
   ```

La identidad de cada chat es `telegram:{chat_id}` (fijada por su token; los headers de delegación se ignoran) y `ALLOWED_CHAT_IDS` sigue siendo obligatoria. `/update` reinicia solo el proceso bot; la API y el motor siguen activos.

### 5. Acceso remoto SIN VPS

Desde un teléfono, `127.0.0.1` apunta al propio teléfono, no a tu equipo. Expón la API con una tunelización o red privada y apunta el cliente a esa URL:

- **Cloudflare Tunnel**, **ngrok** o **Tailscale** son opciones gratuitas de túnel/VPN. Elige según tu caso; esta guía no las avala.
- Configura `API_BASE_URL` en el cliente con la URL del túnel o la IP de tu LAN, por ejemplo `https://mi-tunel.example.com` o `http://192.168.1.20:8000`.
- En el equipo, genera el código de pairing (solo loopback):

  ```powershell
  curl.exe -s -X POST http://127.0.0.1:8000/v1/pairing/code
  # {"code":"a1b2c3","expires_in":300}
  ```
- En el cliente remoto, canjéalo por un token:

  ```powershell
  curl.exe -s -X POST https://mi-tunel.example.com/v1/pairing/exchange -H "Content-Type: application/json" -d "{\"code\":\"a1b2c3\"}"
  # {"token":"<bearer>","client_id":"4f9a2c1b7e03"}
  ```

El flujo completo está en [docs/api/pairing.md](docs/api/pairing.md) y el despliegue con TLS en [docs/api/tls-reverse-proxy.md](docs/api/tls-reverse-proxy.md). El pairing queda para clientes de dispositivo (Flet y el futuro APK, identidad `api:{client_id}`); los tokens de Telegram se provisionan por loopback (ver §4) con `/v1/admin/chat-tokens`.

### 6. Seguridad

- La API bindea **loopback** por defecto (`API_HOST=127.0.0.1`); el TLS termina en un reverse proxy o túnel.
- `POST /v1/pairing/code`, `POST /v1/pairing/revoke`, `POST /v1/admin/chat-tokens` y `DELETE /v1/admin/chat-tokens/{client_id}` solo se permiten desde loopback/admin.
- Los tokens se persisten solo como hash (`sha256`) en SQLite; el token plano se muestra una sola vez. Los tokens de chat viven en `data/telegram_tokens.json` (escritura atómica; en POSIX modo `0600`, en Windows endurecimiento best-effort sujeto a ACL); no commitees ese archivo.
- Mantén `.env` fuera de git (contiene secretos); rota el token y la password.
- No publiques `/metrics` hacia Internet.

### 7. Límites de concurrencia

- `API_MAX_CONCURRENT_TURNS` (default `3`, rango `1-8`): techo **global del proceso**, compartido por Telegram, API y Flet.
- `API_PER_CLIENT_MAX_CONCURRENT_TURNS` (opcional, apagado por defecto): sub-cap por cliente.
- `API_ENGINE_CAPACITY_PATH`: veredicto de capacidad del motor que **capa** el límite si el motor sostuvo menos.
- Al exceder el límite, la API responde `409` con `reason` `session_busy` o `concurrency_limit` y `Retry-After`; no hay cola ni reintento automático.

## Estado del proyecto

- ✅ **2,004 pruebas aprobadas** de **2,010 recolectadas** (6 omitidas por defecto: incluye 4 e2e opt-in y 2 pruebas exclusivas de POSIX)
- ✅ **mypy --strict:** 0 errores en 386 archivos
- ✅ **ruff:** lint y formato limpios
- ✅ **3 cambios SDD archivados:** `core-isolation` (núcleo agnóstico del frontend + ADR), `flet-data-layer` (servicios, DTO y controladores headless), `flet-ui` (shell móvil centrado en el chat, panel, explorador, modo de edición y selector de modelo)

Este es un proyecto personal mantenido por un solo autor. Tiene forma de producción (servidor supervisado, límite de arquitectura impuesto y tipado estricto), pero está hecho para el flujo de trabajo de un único operador.

## Documentación

- [DOCUMENTACION.md](DOCUMENTACION.md) — referencia técnica detallada: arquitectura, configuración, sesiones, backends, permisos, pruebas y resolución de problemas
- [docs/adr/](docs/adr/) — registros de decisiones de arquitectura (ADR) con contexto, alternativas y consecuencias

## Licencia

Este proyecto se distribuye bajo la GNU General Public License v3.0. Ver [LICENSE](LICENSE).

Se eligió el copyleft de la GPLv3 para que cualquier versión derivada del bot permanezca libre y disponible para la comunidad.
