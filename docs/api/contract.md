# Contrato de la API `/v1`

- **Ámbito:** superficie pública HTTP/SSE de `bot-api` (v1).
- **Audiencia:** autores de clientes (APK principal, taller Flet dev-only y Telegram como fallback) y operadores.
- **Fuente de verdad:** el código de `api/routers/` y `api/schemas.py`. Este documento describe lo que está implementado hoy.

## 1. Convenciones generales

- **Prefijo:** toda la superficie pública vive bajo `/v1`. Una ruta fuera de `/v1` responde `404` sin invocar servicios del core.
- **Excepción conocida:** `GET /metrics` se monta en la raíz del proceso (no bajo `/v1`) porque es la ruta convencional de scrapeo de Prometheus; sigue estando protegida.
- **Formato de respuesta:** `application/json; charset=utf-8`. Las marcas de tiempo son cadenas ISO-8601 en UTC con sufijo `Z`.
- **Stream de eventos:** `text/event-stream`.
- **Identificadores:** `turn_id` tiene la forma `t-<12 hex>`; `client_id` es opaco (12 caracteres hex); la conversación autenticada se representa en el servidor como `api:{client_id}` para tokens de pairing o `telegram:{chat_id}` para tokens de chat de Telegram. La identidad se deriva exclusivamente del bearer token.
- **Cuerpos de petición:** se validan con modelos pydantic que **rechazan campos desconocidos** (`extra="forbid"`). Un cuerpo inválido responde `422`.

## 2. Autenticación y rutas abiertas frente a protegidas

El mecanismo primario es `Authorization: Bearer <token>`. Hay dos clases de token:

- **Token de dispositivo (pairing):** se obtiene con el flujo de pairing (ver [`pairing.md`](./pairing.md)) y resuelve a `api:{client_id}` (APK principal y taller Flet dev-only).
- **Token de chat de Telegram:** se emite solo por loopback con `POST /v1/admin/chat-tokens`, queda fijado a `telegram:{chat_id}` y se devuelve una sola vez; el servidor persiste solo `sha256(token)`.

La identidad se deriva únicamente del bearer token. Los headers de delegación (`X-Conversation-Key`, `X-Telegram-Chat-Id`, etc.) se ignoran. En `/v1/events` existe un fallback opcional por query string (`?access_token=`) que solo se habilita con `API_SSE_ALLOW_QUERY_TOKEN` y está apagado por defecto.

| Ruta | Requisito |
|---|---|
| `GET /v1/health` | **Abierta** (liveness, sin datos sensibles). |
| `POST /v1/pairing/exchange` | **Abierta** (paso de arranque que canjea el código por un token). |
| `POST /v1/pairing/code` | **Solo loopback** (operador en el host; sin bearer). |
| `POST /v1/pairing/revoke` | **Solo loopback** (operador en el host; sin bearer). |
| `POST /v1/admin/chat-tokens` | **Solo loopback** (operador en el host; sin bearer). |
| `DELETE /v1/admin/chat-tokens/{client_id}` | **Solo loopback** (operador en el host; sin bearer). |
| `GET /v1/ready` | **Protegida** (Bearer). |
| `GET /metrics` | **Protegida** (Bearer). |
| Resto de rutas `/v1` y `GET /v1/events` | **Protegidas** (Bearer). |

Un token ausente, desconocido, revocado o mal formado responde `401` con el envelope de error.

## 3. Envelope de error

Todo error sale con la misma forma:

```json
{
  "error": {
    "code": "history_unavailable",
    "kind": "history_unavailable",
    "detail": "diagnóstico interno (no es texto de usuario)"
  }
}
```

- `code`: identificador máquina estable.
- `kind`: refleja la clase de fallo del core.
- `detail`: solo diagnóstico; el cliente decide con `status` + `code`.

Los rechazos de concurrencia (`409 busy`) añaden `error.reason` y el encabezado
`Retry-After`:

```json
{
  "error": {
    "code": "busy",
    "kind": "busy",
    "detail": "a turn is already running",
    "reason": "concurrency_limit"
  }
}
```

- `reason="session_busy"`: la MISMA sesión ya tiene un turno activo.
- `reason="concurrency_limit"`: se alcanzó el límite **GLOBAL** del proceso
  (`API_MAX_CONCURRENT_TURNS`), compartido por **todos** los clientes y
  frontends, no un límite por conversación. Con el sub-cap opcional por-cliente
  habilitado, se reutiliza el mismo `reason`.
- `Retry-After: 1` es una pista; el cliente reintenta cuando espera cupo. **No**
  hay cola ni backlog: el turno rechazado nunca se ejecuta.

El rechazo por concurrencia es idéntico para cualquier frontend: el límite es
process-wide y unificado (Telegram, API y Flet in-process comparten el mismo
techo). La respuesta solo cambia en `reason`, nunca en la forma del envelope.

### Códigos de estado y mapeo

| Situación | HTTP | `error.code` | `error.kind` |
|---|---|---|---|
| Validación pydantic / setting inválido | `422` | `invalid_request` | `validation` |
| Token ausente/desconocido/revocado/malformado | `401` | `unauthorized` | `auth` |
| Escape de path / operación de workdir prohibida | `403` | `forbidden` | `workdir` |
| Recurso inexistente (sesión, etc.) | `404` | `not_found` | `session` |
| Sesión ya existente | `409` | `session_exists` | `session` |
| Turno rechazado por concurrencia | `409` | `busy` | `busy` |
| Valor de setting / modelo inválido | `422` | `invalid_value` | `settings` |
| Workdir: entrada inválida no prohibida | `400` | `workdir_error` | `workdir` |
| Fuente de historial caída | `503` | `history_unavailable` | `history_unavailable` |
| Dependencia no disponible (`/v1/ready` degradado) | `503` | `service_unavailable` | `dependency` |
| Excepción inesperada | `500` | `internal_error` | `internal` |

## 4. Endpoints REST

Leyenda: **(P)** = protegida con Bearer. Los DTO se describen con sus campos; el orden no es significativo.

### 4.1 Pairing (autenticación)

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `POST /v1/pairing/code` | loopback | — | `{code, expires_in}` | `200`, `403` (no loopback) |
| `POST /v1/pairing/exchange` | abierta | `{code}` | `{token, client_id}` | `200`, `401` (código desconocido/usado/expirado) |
| `POST /v1/pairing/revoke` | loopback | `{client_id}` | `{revoked: bool}` | `200`, `403` (no loopback) |
| `POST /v1/admin/chat-tokens` | loopback | `{chat_id}` | `{token, client_id, identity}` | `200`, `403` (no loopback), `422` (`chat_id` inválido/0) |
| `DELETE /v1/admin/chat-tokens/{client_id}` | loopback | — | `{revoked: bool}` | `200`, `403` (no loopback) |

Tokens de chat (Telegram): `POST /v1/admin/chat-tokens` emite un token hash-only con identidad fijada `telegram:{chat_id}` y devuelve el secreto una sola vez. `DELETE /v1/admin/chat-tokens/{client_id}` lo revoca; la siguiente petición con ese token responde `401`. El CLI loopback equivalente es `scripts/provision_chat_token.py issue <chat_id>` / `revoke <client_id>`; el bot guarda el token por chat en `data/telegram_tokens.json`. Los tokens de pairing de Flet/APK conservan `api:{client_id}` sin re-pairing.

El código de pairing (`POST /v1/pairing/code`) es loopback-admin: un cliente remoto como el APK no llama a esa ruta desde el dispositivo. El APK es exchange-only en dispositivo: canjea un código entregado fuera de banda por `POST /v1/pairing/exchange` o arranca con un token pre-provisionado en almacenamiento escribible (`FLET_APP_STORAGE_DATA`); el taller Flet dev-only conserva el flujo loopback. El contrato `/v1` no cambia por cliente; el flujo completo está en [`../flet-apk.md`](../flet-apk.md).

### 4.2 Salud y métricas

| Método y ruta | Auth | Respuesta | Estados |
|---|---|---|---|
| `GET /v1/health` | abierta | `{status, uptime, version}` | `200` |
| `GET /v1/ready` | **(P)** | `{ready, engine_healthy, store_readable, api_enabled}` | `200`, `503` (no listo) |
| `GET /v1/health/snapshot` | **(P)** | `HealthSnapshotOut` | `200` |
| `GET /metrics` | **(P)** | Texto Prometheus (`text/plain; version=0.0.4`) | `200`, `401` |

`/v1/health` no toca auth, engine ni almacén (`bot.py` lo sondea al arrancar con backoff acotado). `/v1/ready` reporta engine sano + almacén legible + `API_ENABLED`. `API_ENABLED` es un flag de **readiness**: `api_main.py` siempre sirve `/v1`; el flag solo se refleja en `api_enabled` (y condiciona `ready`). `GET /v1/health/snapshot` devuelve el `HealthSnapshotOut` del core (`version`, `uptime_seconds`, `python`, `connected`, `bot_user`, `oc_session_count`, `workdir`, `model`); el bot fusiona ese snapshot con su probe local de conectividad.

`GET /metrics` expone, entre otras, las métricas de concurrencia (R-OBS-01):

| Métrica | Tipo | Significado |
|---|---|---|
| `active_turns` | gauge | Turnos actualmente activos. |
| `turn_rejections_total{reason}` | counter | Rechazos por `session_busy` o `concurrency_limit`. |
| `concurrency_limit` | gauge | Límite efectivo vigente (degradado si aplica). |

### 4.3 Sidebar y conversaciones

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `GET /v1/sidebar` | **(P)** | — | `SidebarSnapshot` | `200` |
| `GET /v1/conversations` | **(P)** | query `limit` (1–200, default 50) | `ConversationSummary[]` | `200` |
| `GET /v1/conversations/{handle}/messages` | **(P)** | `{handle}` = handle o `ses_`; query `limit` (1–200, default 50), `before` (int, cursor) | `Message[]` | `200` (draft vacío → `[]`), `404` (handle desconocido), `503` (historial caído) |
| `POST /v1/conversations/new` | **(P)** | — | `SessionInfo` | `201` |
| `POST /v1/conversations/{handle}/open` | **(P)** | `{handle}` = handle o `ses_`; body `{title?}` (opcional) | `{name}` | `200`, `404` |
| `PATCH /v1/conversations/{real_id}` | **(P)** | `{title}` | `SessionInfo \| null` | `200` |

DTO principales:

- `SidebarSnapshot`: `sessions: ConversationSummary[]`, `active_real_id`, `active_name`, `workdir`, `model`, `profile_name`, `state` (`"idle"` \| `"running"`). `sessions[]` incluye los drafts (`real_id: null`, `name`, `pending: true`, `busy: false`).
- `ConversationSummary`: `real_id` (**nullable**), `name` (handle estable), `pending`, `busy`, `title`, `created_at`, `updated_at`, `message_count`, `directory`, `agent`, `is_active`, `adopted_name` (alias deprecado de `name`).
- `Message`: `id`, `role`, `text`, `timestamp`, `parts: [{type, text}]`.
- `SessionInfo`: `name`, `real_id`, `title`, `created`, `last_used`, `prompt_count`, `is_active`, `workdir`.

El **handle** es el `session_name` estable (`chat-N`, `default`, adoptado) y no cambia al capturar el `ses_`. Un draft (creado con "+") es listable y abrible por su handle **antes** del primer prompt: su `real_id` es `null` hasta que el primer turno captura el `ses_`. El sistema auto-limpia los drafts vacíos abandonados (`real_id is null`, `prompt_count == 0`, no activos) y conserva el draft activo vacío y cualquier draft con al menos un prompt.

Un fallo real de historial responde `503 history_unavailable`, nunca `200 []`; un draft vacío sí es `200 []` (vacío legítimo).

### 4.4 Sesiones (recursos secundarios/de depuración)

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `GET /v1/sessions/discover` | **(P)** | — | `DiscoveredSession[]` | `200` |
| `POST /v1/sessions/adopt` | **(P)** | `{real_id, name}` | `{adopted, name, real_id}` | `200` |
| `GET /v1/sessions` | **(P)** | — | `{sessions, unadopted}` | `200` |
| `POST /v1/sessions` | **(P)** | `{name}` | `SessionInfo` | `201`, `422` (sin nombre), `409` |
| `GET /v1/sessions/{name}` | **(P)** | — | `SessionDetails` | `200`, `404` |
| `POST /v1/sessions/{name}/switch` | **(P)** | — | `SessionInfo` | `200`, `404` |
| `DELETE /v1/sessions/{name}` | **(P)** | — | `{deleted_name, opencode_kept, opencode_id}` | `200`, `404` |

`SessionDetails`: `name`, `real_id`, `title`, `created`, `last_used`, `prompt_count`, `enrichment`. El flujo principal del cliente usa `/v1/sidebar`; estas rutas son de depuración.

### 4.5 Prompts y ciclo de vida del turno

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `POST /v1/prompts` | **(P)** | `{text, client_msg_id?, session?, source_label?, strings?}` | `202 {turn_id, status, session, session_id?}` | `202`, `409` (busy), `403` (denegado) |
| `POST /v1/prompts/cancel` | **(P)** | `{session?}` | `{cancelled}` | `200` |
| `GET /v1/prompts/state` | **(P)** | query `session` (opcional) | `{busy, session_id, server_status, session}` | `200` |
| `POST /v1/prompts/reconcile` | **(P)** | `{session?}` | `ReconcileResult` | `200` |

- `session` es el handle de la sesión destino. Omitirlo opera sobre la sesión **activa** (compat con clientes que aún no lo envían).
- `POST /v1/prompts` responde `202` con `status="running"`, `session` (el handle resuelto) y `session_id?` cuando ya se conoce; ejecuta el turno como tarea de fondo que **sobrevive** a la desconexión HTTP.
- Con `backend="server"` se admiten hasta `max_concurrent_turns` sesiones **distintas** en paralelo. El techo es **GLOBAL del proceso** (process-wide): lo comparten todos los clientes y los otros frontends in-process, no es un cupo por conversación. Un prompt en otra sesión con cupo responde `202`; la **misma** sesión responde `409 busy` con `reason="session_busy"`; al exceder el límite global responde `409 busy` con `reason="concurrency_limit"`. En ambos casos hay `Retry-After` y **no** se encola. El límite efectivo es `min(API_MAX_CONCURRENT_TURNS, engine.supported_turns)`. Con `backend="cli"` el límite efectivo es `1` (serial).
- `GET /v1/prompts/state?session=` devuelve el estado de **esa** sesión; sin `session` devuelve el agregado compatible (`busy` booleano).
- `POST /v1/prompts/cancel {session}` cancela **solo** esa sesión (sin `session`, la activa) y es idempotente.
- `client_msg_id` aporta idempotencia persistente en SQLite (`API_STATE_DB`, default `data/api_state.db`, separada de `API_TOKENS_PATH`). La entrada `(cid, client_msg_id)` guarda `turn_id`, `status`, `created_at`, `updated_at` y `expires_at`; la vigencia es `API_IDEMPOTENCY_WINDOW` (default `600` s, configurable).
  - **Reserva atómica:** la reserva ocurre antes de `submit`. Dos peticiones concurrentes con el mismo `client_msg_id` producen un solo turno; la duplicada responde `202` con el `turn_id` y el `status` persistidos sin segundo submit.
  - **Estados persistidos:** `running` → `completed` \| `error` \| `cancelled` según el evento terminal. Un reintento posterior devuelve el estado real persistido.
  - **Reinicio:** un reintento dentro de la ventana tras reiniciar el API devuelve el mismo `turn_id`/estado sin crear un turno nuevo. Las entradas `running` huérfanas del proceso anterior se transicionan a `error` al inicializar el store (barrido único), lo que evita doble submit y un `running` eterno.
  - **Expiración:** una entrada con `expires_at` vencido se comporta como nueva y se poda de forma perezosa (al reservar/consultar) y en tareas periódicas (~60 s).
  - **Rechazo limpio:** si `submit` responde `409 busy` o `403` denegado, la reserva `running` recién creada se elimina (`delete_if_running`) para no dejar un estado fantasma.
  - **Fail-open:** si la DB de estado falla, el servidor registra el fallo y opera con el store en memoria; un fallo de persistencia de idempotencia nunca produce `5xx`.
- `source_label` y `strings` son campos **aditivos opcionales**: Telegram los envía para conservar su etiqueta (`"📱 Telegram"`) y su copy; los clientes existentes que los omiten mantienen el copy por defecto (`"API"`/`API_STRINGS`) y la misma forma de respuesta.
- `ReconcileResult`: `session_id`, `server_status`, `aborted_stale`, `busy`.

### 4.6 Permisos

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `GET /v1/permissions` | **(P)** | — | `{requests: PermissionRequest[]}` | `200` |
| `POST /v1/permissions/{request_id}/reply` | **(P)** | `{reply}` (`once`\|`always`\|`reject`) | `{accepted: bool}` | `200` |

- `GET /v1/permissions` devuelve solo las solicitudes abiertas de sesiones del cliente (recuperación tras reconexión).
- Un `request_id` inexistente o ya resuelto responde `accepted: false`; no se crea una resolución ficticia.
- `PermissionRequest`: `id`, `session_id`, `permission`, `patterns`, `metadata`, `always`, `message_id`, `call_id`.

### 4.7 Modelos, estado, workdir y settings

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `GET /v1/models` | **(P)** | — | `ModelCatalogSnapshot` | `200` |
| `PUT /v1/models/current` | **(P)** | `{model}` | `{model}` | `200`, `422` (modelo inválido) |
| `GET /v1/status` | **(P)** | — | `StatusSnapshot` | `200` |
| `GET /v1/workdir` | **(P)** | — | `WorkdirSummary` | `200` |
| `GET /v1/workdir/ancestors` | **(P)** | query `path` (opcional) | `{ancestors: string[]}` | `200`, `400/403` |
| `GET /v1/workdir/list` | **(P)** | query `path` (opcional) | `DirectoryListing` | `200`, `400/403` |
| `POST /v1/workdir/select` | **(P)** | `{path}` | `DirectoryEntry` | `200`, `400/403`, `422` |
| `POST /v1/workdir/create` | **(P)** | `{parent, name}` | `DirectoryEntry` | `200`, `400/403` |
| `POST /v1/workdir/rename` | **(P)** | `{path, name}` | `DirectoryEntry` | `200`, `400/403` |
| `DELETE /v1/workdir` | **(P)** | query `path` | `DirectoryEntry` | `200`, `400/403` |
| `GET /v1/settings` | **(P)** | — | `ChatSettings` | `200` |
| `PUT /v1/settings/{key}` | **(P)** | `{value}` (escalar) | `{key, value}` | `200`, `422` (valor inválido) |

DTO principales:

- `ModelCatalogSnapshot`: `options: [{id, provider, label, is_default}]`, `groups: [{provider, label, options}]`, `source`, `degraded`, `fetched_at`.
- `StatusSnapshot`: `session_name`, `session_real_id`, `model`, `branch`, `workdir`, `provider`, `session_count`, `created`, `last_used`, `prompt_count`, `uptime_seconds`, `created_fallback`, `last_used_fallback`, y los campos de capacidad `backend` (`"server"`\|`"cli"`), `parallel` (bool) y `max_concurrent_turns` (límite **efectivo**, ya degradado si la validación del motor lo capó).
- `WorkdirSummary`: `current`, `roots`, `recent`, `workdir`.
- `DirectoryListing`: `path`, `parent`, `entries: [{name, path, is_dir, is_git, is_symlink}]`, `ancestors`, `is_git`, `is_writable`.
- `DirectoryEntry`: `name`, `path`, `is_dir`, `is_git`, `is_symlink`.
- `ChatSettings`: `model`, `timeout`, `workdir`, `provider`.

Escape de path y operaciones prohibidas responden `403 forbidden` (`error.kind = "workdir"`); entradas inválidas responden `400 workdir_error`. Un `value` booleano o no escalar en settings responde `422`.

### 4.8 Extras core-backed (Telegram)

Todas requieren Bearer y usan DTOs de `api/schemas.py` (re-exportados por `gateway/dto.py`). Son las operaciones que Telegram necesita del core; `/update` y `get_me` permanecen locales al proceso bot y no tienen endpoint `/v1`.

| Método y ruta | Auth | Petición | Respuesta | Estados |
|---|---|---|---|---|
| `POST /v1/transcriptions` | **(P)** | audio por multipart (`audio`/`file`/`voice`) o cuerpo crudo (`?filename=`), límite 25 MiB | `{text: string \| null}` | `200`, `413`, `422`, `504` |
| `POST /v1/pull-requests/branch-name` | **(P)** | `{title}` | `{branch_name}` | `200`, `422` |
| `POST /v1/pull-requests` | **(P)** | `{title, branch_name?}` | `PullRequestOutcomeOut` | `200`, `422` |
| `POST /v1/sessions/active/reset` | **(P)** | — | `ResetActiveOut {name}` | `200` |
| `GET /v1/workdir/projects` | **(P)** | — | `ProjectsSnapshotOut` | `200` |
| `POST /v1/workdir/projects/switch` | **(P)** | `{query}` | `ResolveResultOut` | `200`, `422` |
| `GET /v1/health/snapshot` | **(P)** | — | `HealthSnapshotOut` | `200` |

- `TranscriptionOut`: `text` (`null` si la transcripción no está habilitada). Errores: `413 payload_too_large`, `422 invalid_request`, `504 timeout`.
- `PullRequestOutcomeOut`: `created`, `nothing_to_commit`, `title`, `url`, `output`, `branch_name`, `error_stage`, `error_detail`.
- `ProjectsSnapshotOut`: `root`, `current`, `entries[]`, `error?`; `ResolveResultOut`: `query`, `found`, `entry?`, `candidates[]`, `error?`. El error de proyecto es discriminado (`kind`, `root`, `query`, `candidates`).
- `POST /v1/sessions/active/reset` limpia el ID de la sesión activa preservando nombre y modelo.
- `HealthSnapshotOut`: `version`, `uptime_seconds`, `python`, `connected`, `bot_user`, `oc_session_count`, `workdir`, `model` (core-only; el bot fusiona su probe local de conectividad).

### 4.9 Capacidad del motor y degradación

El límite configurado es `API_MAX_CONCURRENT_TURNS` (default `3`, rango `1-8`);
es un límite **GLOBAL del proceso** compartido por todos los frontends, no por
conversación. El knob opcional `API_PER_CLIENT_MAX_CONCURRENT_TURNS` (apagado por
defecto) añade un sub-cap por cliente sin reducir el techo global y usa el mismo
`reason="concurrency_limit"`.
La capacidad real del motor se valida con el arnés SOLO-server
[`engine-validation.md`](./engine-validation.md), que escribe un veredicto en
`API_ENGINE_CAPACITY_PATH`. Al arrancar, el bot **capa** el límite al valor
validado si es menor (nunca lo sube) y registra `event=engine_capacity_degraded`.
`GET /v1/status.max_concurrent_turns` y `GET /metrics.concurrency_limit`
reflejan siempre el límite **efectivo**; el comportamiento sigue siendo correcto
(`409`, sin corrupción) aunque el límite sea `1`. Un arnés en `SKIP` no escribe
veredicto: el default configurado queda intacto.

## 5. Stream de eventos SSE

### 5.1 Apertura

```
GET /v1/events
Authorization: Bearer <token>
Last-Event-ID: <n>        # opcional, para reanudar
                        # ?session=<handle> opcional, filtra por sesión
```

Respuesta `text/event-stream`. Al conectar, el servidor envía:

1. `retry: <API_SSE_RETRY_MS>` (pista de backoff del cliente).
2. Un evento `hello`.
3. Replay de eventos durables posteriores a `Last-Event-ID` desde el event-log persistente (y el buffer en memoria) **o** un `resync` según las reglas de §5.1.1.
4. Eventos en vivo y un heartbeat `: hb <id>` cada `API_SSE_HEARTBEAT` segundos.

El stream está acotado a la conversación del cliente autenticado: un token de chat `telegram:{chat_id}` solo recibe eventos de esa conversación y no hay broadcast entre chats. Con `?session=<handle>` se filtran **replay y eventos en vivo** por `session_name` (o `session_id`); los marcos de control `hello` y `resync` **siempre pasan** (no se filtran). Sin `?session` el cliente recibe el stream completo de la conversación. Cerrar la conexión **no** cancela el turno. La conexión es solo transporte: no ejecuta `reconcile` por sí misma; el cliente obtiene la verdad del servidor con `GET /v1/prompts/state?session=` al (re)conectar.

#### 5.1.1 Event-log durable, retención y replay

- **Persistencia:** los eventos durables se guardan por conversación en SQLite (`API_STATE_DB`, la misma DB que la idempotencia) con `(conversation, event_id, type, payload, created_at)`. Tipos durables: `turn.started`, `turn.text`, `turn.completed`, `turn.cancelled`, `turn.error`, `permission.asked`, `permission.resolved`. `hello`, `resync`, `turn.progress` y `turn.delta` **no** se persisten ni se replayan.
- **IDs monótonos:** `event_id` es estrictamente creciente por conversación y se restaura tras reiniciar el API desde el cursor persistido y el máximo `event_id` durable; los IDs nuevos nunca reutilizan valores históricos.
- **Retención:** por conversación se retienen como máximo `API_EVENT_LOG_MAX_EVENTS` eventos durables (default `512`, rango `1-100000`) y con antigüedad máxima `API_EVENT_LOG_TTL_SECONDS` (default `86400` s = 24 h, rango `1-31536000`). La poda corre al escribir, al arrancar y periódicamente (~60 s); actualiza el `floor` (`evicted_upto`) al mayor `event_id` durable eliminado.
- **Reglas de replay (`last_event_id` = L, cursor = mayor id emitido, floor = mayor durable podado):**
  1. Sin `Last-Event-ID` no hay replay ni `resync`.
  2. `L < 0` o `L > cursor` → `resync` con `reason="unknown"`.
  3. `L < floor` → `resync` con `reason="expired"` (fuera de retención/TTL).
  4. `floor <= L <= cursor` → replay ordenado de eventos durables con `event_id > L` hasta el snapshot de la conexión y luego stream en vivo, sin `resync`. Un `Last-Event-ID` que apunta a un evento efímero (`turn.delta`/`turn.progress`) o transitorio dentro de esa ventana se acepta sin falso `unknown`; recibe los durables posteriores y continúa en vivo.
- **Sin duplicados:** el replay fusiona persistencia y buffer en memoria deduplicando por `event_id`; los eventos con id mayor al snapshot llegan una sola vez por la cola en vivo. El replay se sirve tras reiniciar el API si el ID sigue retenido.
- **Fail-open:** si falla la escritura durable, el evento se despacha en vivo, se registra el fallo y el sink degrada a memoria; si el replay no puede servirse desde el log (lectura caída o degradación), el servidor emite `resync` (`unknown` u `overflow` según el caso) en lugar de un `5xx` o de colgar el stream.
- **Razones de `resync`:** `expired` (fuera de retención/TTL) y `unknown` (nunca visto, inválido o futuro) son propias del event-log durable; `overflow` y `backpressure` se conservan para saturación del buffer vivo y evicción sin persistencia.

**Replay multi-terminal (P2).** Con varios turnos concurrentes el sink conserva
un terminal por `turn_id`. `replay(Last-Event-ID)` devuelve **todos** los
terminales con `event_id > last`, ordenados por `event_id`, deduplicados; un
terminal de un turno nunca reemplaza al de otro. Un `turn.error` o
`turn.cancelled` de una sesión no borra los terminales de las demás.

> **R-SSE-09 — DESCARTADO en v1.** El reconcile automático al conectar SSE y el evento `status.changed` de bienvenida **no** se implementan en v1 (el servidor no reconcilia en el handshake). El cliente obtiene el estado real llamando a `GET /v1/prompts/state` al (re)conectar. Esto mantiene el transporte delgado y evita bloquear el handshake en una llamada al engine.

### 5.2 Forma del sobre (JSON en `data:`)

```json
{
  "v": 1,
  "type": "turn.progress",
  "event_id": 42,
  "conversation": "api:4f9a2c1b7e03",
  "turn_id": "t-8d1c0a2f9b3e",
  "session_id": "ses_abc123",
  "session_name": "chat-1",
  "ts": "2026-12-01T17:04:11.512Z",
  "payload": { "text": "procesando", "coalesced": true }
}
```

En el cable:

```
id: 42
event: turn.progress
data: {"v":1,"type":"turn.progress","event_id":42,...}
```

- `event_id` es estrictamente creciente por conversación y se restaura tras reiniciar el API desde el event-log persistente. Los eventos efímeros (`turn.delta`, `turn.progress`) consumen `event_id` de la misma secuencia, pero no se persisten ni se replayan.
- Cada evento de turno lleva `session_id`, `turn_id` y `session_name` (nullable en marcos de control), para atribuir el progreso/respuesta a la sesión de origen.
- El progreso (`turn.progress`) se **coalesce** por turno: solo se emite la última actualización de cada `turn_id`; los intermedios se descartan y el progreso de un turno nunca pisa el de otro. `turn.progress` es solo-cola, no se persiste y no se replaya.
- Cada turno entrega **exactamente un** evento terminal (`turn.completed`, `turn.cancelled`, `turn.error`) identificado por su `turn_id`. Los terminales nunca se descartan bajo backpressure; si el buffer solo contiene terminales se emite un `resync` y el replay los recupera.

#### 5.2.1 Streaming incremental `turn.delta` (efímero)

`turn.delta` es un evento aditivo sobre el sobre `v:1` con payload `{turn_id, seq, delta, kind}`:

```json
{
  "v": 1,
  "type": "turn.delta",
  "event_id": 43,
  "conversation": "api:4f9a2c1b7e03",
  "turn_id": "t-8d1c0a2f9b3e",
  "session_id": "ses_abc123",
  "session_name": "chat-1",
  "ts": "2026-12-01T17:04:11.480Z",
  "payload": {
    "turn_id": "t-8d1c0a2f9b3e",
    "seq": 1,
    "delta": "Hola ",
    "kind": "text"
  }
}
```

- `kind` es siempre `"text"`; el razonamiento del agente nunca se emite en `turn.delta`.
- `seq` es estrictamente creciente por `turn_id`, empieza en `1` y avanza una vez por cada `turn.delta` emitido (unidad de coalescing). Puede haber huecos si un suscriptor lento descarta deltas; el cliente reconcilia con `turn.text`.
- **Coalescing:** los deltas se agrupan dentro de `API_STREAM_DELTA_FLUSH_MS` (default `50` ms; `0` emite cada delta de inmediato; rango `0-1000`) concatenando el texto en orden. Los deltas pendientes se vacían antes de `turn.text` y del terminal, y no se emite ningún delta después del terminal.
- **Efímero:** `turn.delta` consume `event_id` de la secuencia de la conversación, pero **no** entra al buffer de replay, **no** se persiste en SQLite y **no** aparece en replays tras reiniciar. `turn.text` sigue siendo la fuente autoritativa del texto final.
- **Backpressure:** ante suscriptor lento se descartan solo deltas no terminales (sin bloquear el turno ni desalojar eventos durables o terminales); el cliente recibe `turn.text` y el terminal y reconcilia el texto.
- **Compatibilidad:** un cliente antiguo que ignora `turn.delta` sigue completando el turno con `turn.progress`, `turn.text` y el terminal sin cambios. El backend `cli` no emite `turn.delta`.

### 5.3 Vocabulario de eventos

| `type` | `payload` | Significado |
|---|---|---|
| `hello` | `{conversation, heartbeat_s, retry_ms}` | Apertura del stream. |
| `resync` | `{reason, last_event_id}` | El cliente debe re-consultar historial y estado. `reason` ∈ `expired` \| `unknown` \| `overflow` \| `backpressure`. `expired`: fuera de retención/TTL; `unknown`: nunca visto/inválido/futuro; `overflow`/`backpressure`: saturación del buffer vivo o replay degradado. |
| `turn.started` | `{}` | Comienza un turno. |
| `turn.progress` | `{text, coalesced: true}` | Progreso coalescido (solo cola; efímero, sin replay ni persistencia). |
| `turn.delta` | `{turn_id, seq, delta, kind: "text"}` | Texto incremental visible (efímero: no se persiste ni se replaya; `seq` creciente por turno desde 1). |
| `turn.text` | `{text}` | Texto final autoritativo del asistente (evento discreto). |
| `turn.completed` | `{text}` | Turno completado (terminal). |
| `turn.cancelled` | `{text}` | Turno cancelado (terminal). |
| `turn.error` | `{kind: "turn_error", detail}` | Turno fallido (terminal). |
| `permission.asked` | `{request_id, permission, patterns, agent, metadata_summary}` | El core solicita un permiso; se emite solo en el sink SSE de la conversación dueña (resuelta con `SessionConvIndex`). |
| `permission.resolved` | `{request_id, reply, timed_out, via}` | El permiso se resolvió. `via` ∈ `ui` \| `timeout` \| `cancel` \| `turn_ended`. |
| `status.changed` | `{busy, server_status, session_id}` | **Reservado** en v1 y **descartado junto con R-SSE-09**: no se emite al conectar; el cliente usa `GET /v1/prompts/state`. |

Tipos durables persistidos y replayables: `turn.started`, `turn.text`, `turn.completed`, `turn.cancelled`, `turn.error`, `permission.asked` y `permission.resolved`. Tipos efímeros o transitorios (no persistidos ni replayados): `hello`, `resync`, `turn.progress` y `turn.delta`.

### 5.4 Configuración de streaming y persistencia

Todos los knobs se leen de forma defensiva (valor inválido o fuera de rango → default + WARN, sin fail-fast) y están documentados en `.env.example`.

| Variable | Default | Rango / notas |
|---|---|---|
| `API_STATE_DB` | `data/api_state.db` | SQLite de estado (idempotencia + event-log SSE durable), separada de `API_TOKENS_PATH` (`data/api_tokens.db`). Vacío/ausente → default. |
| `API_IDEMPOTENCY_WINDOW` | `600` s | Vigencia de entradas `(cid, client_msg_id)`; las expiradas se tratan como nuevas. |
| `API_EVENT_LOG_MAX_EVENTS` | `512` | Máximo de eventos durables retenidos por conversación; rango `1-100000`. |
| `API_EVENT_LOG_TTL_SECONDS` | `86400` s (24 h) | Antigüedad máxima de eventos durables; rango `1-31536000`. |
| `API_STREAM_DELTA_FLUSH_MS` | `50` ms | Ventana de coalescing de `turn.delta`; `0` = emisión inmediata; rango `0-1000`. |
| `FLET_STREAM_MAX_FPS` | `20` fps | Tope de `page.update()` en Flet desktop/web y APK; rango `1-60`. |
| `TELEGRAM_STREAM_EDIT_INTERVAL_S` | `1.0` s | Intervalo mínimo entre ediciones de la burbuja en Telegram; rango `0.05-30.0`. |

- `API_STATE_DB` usa SQLite single-writer con WAL y `busy_timeout`, y el I/O corre fuera del event loop (executor de un hilo) para no bloquear peticiones ni SSE.
- **Fail-open:** un fallo de SQLite se registra y degrada a memoria (idempotencia en memoria / event-log en vivo); nunca convierte una respuesta HTTP en `5xx`.
- **Clientes:** el APK (principal) y el taller Flet desktop/web dev-only comparten el mismo código `flet_app` (mismos `turn.delta`/`turn.text`/terminales, idempotencia y throttle `FLET_STREAM_MAX_FPS`); la diferencia es el runtime (Python en la PC frente a Python en el dispositivo). El taller usa `run_workshop.bat`/`FLET_APP_RUNTIME=workshop`; el APK es exchange-only en onboarding/Ajustes. Su build, red, almacenamiento y pairing fuera de banda se documentan en [`../flet-apk.md`](../flet-apk.md).

## 6. Referencias

- [`tls-reverse-proxy.md`](./tls-reverse-proxy.md) — despliegue con TLS.
- [`pairing.md`](./pairing.md) — flujo de alta de dispositivos.
- [`engine-validation.md`](./engine-validation.md) — arnés solo-server y degradación del límite.
- [`target-architecture.md`](./target-architecture.md) — arquitectura objetivo y follow-on.
- [`../flet-apk.md`](../flet-apk.md) — cliente APK Android: build, red, almacenamiento, pairing y ciclo de vida.
