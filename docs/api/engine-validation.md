# Validación de capacidad del motor

- **Ámbito:** arnés de concurrencia SOLO-server y degradación del límite efectivo.
- **Requisitos:** R-ENGINE-01 / R-ENGINE-02.
- **Herramienta:** `scripts/engine_validation.py`.
- **Motor:** OpenCode v2 (`/api/*`), contrato v2.6.6; sin rutas v1.

## 1. Qué valida y qué no

El motor OpenCode es el límite real de cuántos turnos pueden correr en paralelo.
El arnés valida esa capacidad de forma determinista contra el servidor v2:

- levanta **únicamente** el servidor OpenCode (`opencode serve`);
- **nunca** inicia el bot de Telegram ni la GUI de Flet;
- usa Basic auth con usuario fijo `opencode` y la contraseña resuelta
  (`OPENCODE_PASSWORD` preferida; `OPENCODE_SERVER_PASSWORD` heredada solo si la
  primera está vacía/ausente); **nunca** registra la contraseña;
- espera la salud v2 con `GET /api/info` autenticado (JSON con `version >= 2`);
  un `200` HTML, `401`, JSON inválido o una versión anterior se rechazan;
- crea 1..N sesiones distintas en el **mismo workdir** con
  `POST /api/session` (`location.directory`); antes del prompt, las sesiones
  existentes se configuran con `/api/session/{id}/model` y `/agent` solo si
  difieren, y el prompt se envía con `POST /api/session/{id}/prompt` `{text}`;
- el stream SSE `GET /api/event` se abre antes del prompt y se filtra por id de
  sesión;
- envía a cada sesión un prompt con un **marcador único**;
- comprueba, por turno: terminal dentro del timeout, texto final con su propio
  marcador y **ninguno** de los marcadores ajenos (sin texto cruzado).

Si el arnés no puede ejecutarse (sin binario, sin `OPENCODE_PASSWORD` ni su
fallback heredado, servidor que no arranca o no es v2, o ni siquiera un turno
completa), termina en **SKIP**. Un SKIP **no** escribe veredicto y **no** baja el
límite: se conserva el default configurado. Nunca se anuncia paralelismo no
comprobado. Los tests e2e del arnés (4 por defecto) son opt-in con
`RUN_ENGINE_HARNESS=1` y no arrancan servidores reales; sin el gate quedan
omitidos.

## 2. Ejecución

```powershell
# Solo cuando se quiera validar de verdad (consume tokens del modelo).
$env:RUN_ENGINE_HARNESS = "1"
.venv\Scripts\python.exe scripts\engine_validation.py
```

El arnés imprime un reporte legible y escribe dos artefactos ignorados por git:

| Archivo | Contenido |
|---|---|
| `data/engine_validation_report.json` | Reporte completo por nivel (turnos, terminal, texto, time-to-first-token, RSS/CPU). |
| `data/engine_capacity.json` | Veredicto consumido por el bot al arrancar (`supported_turns`, `degraded`). |

### Variables de entorno del arnés

| Variable | Default | Descripción |
|---|---|---|
| `RUN_ENGINE_HARNESS` | apagado | Opt-in. `1`/`true`/`yes`/`on` habilita el arnés. |
| `OPENCODE_PASSWORD` | `""` | Basic auth v2 (usuario fijo `opencode`). Preferida; si está vacía/ausente se usa `OPENCODE_SERVER_PASSWORD` como fallback heredado. Sin ninguna de las dos el arnés hace SKIP. |
| `ENGINE_HARNESS_MAX_N` | `3` | Nivel máximo a validar (acotado a `1-8` y al límite configurado). |
| `ENGINE_HARNESS_TIMEOUT` | `120` | Timeout por turno, segundos (mínimo `30`). |
| `ENGINE_HARNESS_MODEL` | `DEFAULT_MODEL` | Modelo a usar (`provider/model#variant` opcional). |
| `ENGINE_HARNESS_WORKDIR` | `OPENCODE_WORKDIR` | Workdir de las sesiones; debe existir. |
| `ENGINE_HARNESS_CANCEL` | apagado | `1` ejecuta además la prueba opcional de cancelar B dejando A/C vivas. |

### Salidas y códigos de proceso

| Resultado | Exit | Veredicto escrito | Significado |
|---|---|---|---|
| **PASS** | `0` | sí (`degraded=false`) | El motor sostiene todo lo solicitado. |
| **DEGRADED** | `1` | sí (`degraded=true`) | Sostiene el mayor N que pasó; el límite efectivo se capa a ese N. |
| **SKIP** | `2` | no | No se pudo validar aquí; el default configurado queda intacto. |

## 3. Recursos

- **Time-to-first-token:** medido desde el primer callback de progreso de cada
  turno.
- **RSS/CPU del servidor:** si `psutil` está instalado, se muestrea el proceso
  del servidor (`peak_rss_bytes`, `cpu_seconds`). Si no está, el reporte indica
  `peak_rss=n/a` y la validación sigue (no es una dependencia obligatoria).

## 4. Cómo se aplica la degradación

Al arrancar, `build_prompt_stack` lee el veredicto en `API_ENGINE_CAPACITY_PATH`:

```
límite efectivo = min(API_MAX_CONCURRENT_TURNS, supported_turns)
```

- El veredicto **solo capa**, nunca sube por encima de lo configurado ni fuera
  del rango `1-8`.
- Si capa el valor, se registra `event=engine_capacity_degraded` con
  `configured_limit`, `supported_turns` y `effective_limit`.
- `GET /v1/status.max_concurrent_turns` y `GET /metrics.concurrency_limit`
  reportan el valor **efectivo**.
- Con el límite degradado el comportamiento sigue siendo correcto: los turnos
  sobrantes reciben `409 busy` con `reason="concurrency_limit"` y `Retry-After`,
  sin cola ni corrupción.

Para ignorar un veredicto existente, apunta `API_ENGINE_CAPACITY_PATH` a una
ruta inexistente o déjalo vacío; para volver a validar, vuelve a correr el arnés.

## 5. Conflicto de workdir (informativo)

El arnés usa el mismo workdir a propósito: es el caso real de dos sesiones que
pueden tocar los mismos archivos. La UI muestra un aviso (banner la primera vez,
indicador discreto después), pero **no serializa** los turnos: la concurrencia
solo está sujeta al límite global. Ver la sección de concurrencia en
[`contract.md`](./contract.md).

## 6. Sondas v2 read-only y checklist manual

### 6.1 Sondas ejecutadas (read-only, sin iniciar/detener servidores ni turnos de modelo)

Ejecutadas el 2026-12-20 contra el binario instalado `opencode v2.6.6` y su
servicio en segundo plano, solo con comandos de lectura y SQLite `mode=ro`.
Valores representativos (no secretos; los conteos cambian con el uso):

| Comando | Resultado observado |
|---|---|
| `opencode --version` | `opencode v2.6.6`. |
| `opencode api GET /api/info` | `200` JSON con `version: "2.6.6"`, claves `version,pid,hostname,urls,paths,capabilities` (sin contraseña). |
| `opencode api GET '/api/session?limit=2&order=desc'` | `{data:[2], cursor:{previous,next}}`; orden descendente confirmado por `time.updated`; claves de sesión `id,parentID,projectID,agent,model,cost,tokens,time,title,location`. La forma `--param` no aplicó el límite en la prueba; la query en la ruta sí. |
| `opencode api GET /api/session/active` | `{data:{<session_id>:{type:"running"}}}`; 1 sesión activa de tipo `running`. |
| `opencode session list -n 2 --format json` | Arreglo de 2 objetos con claves `id,title,updated,created,projectId,directory`; `updated`/`created` en milisegundos epoch (`> 10^12`). |
| `opencode models` | 38 líneas planas `provider/model` (p. ej. `deepseek/deepseek-flash`, `deepseek/deepseek-v4-pro`, `github-copilot/auto`), sin flag verbose. |
| SQLite `~/.local/share/opencode/opencode.db` (`mode=ro`) | Esquema con `session_v2`, `session_message`, `session_part`, `session_inbox`, `permission`, `event` y las tablas legacy `session`/`message`/`part`. Snapshot: `session_v2=859`, `session_message=26288`, `session_part=2452`, `session=841`, `message=24621`, `part=113125`; solape sesiones `841`, solo-v2 `18`; mensajes solape `24580`, solo-v2 `1708`, solo-legacy `41`; tipos de mensaje `user/assistant/system/synthetic/idle/compaction/agent-switched`; tipos de parte `text/reasoning/tool`. Columnas de `session_v2`: `id,parent_id,directory,title,version,agent,model,time_created,time_updated,...` (más `fork_*`, tokens, metadata). |
| `opencode run --help` / `opencode session list --help` / `opencode api --help` | Confirman `--session` = continuar-o-crear-si-falta, `--format json`, `--max-count/-n`, `--server`, `--standalone`, y flags existentes `--auto`/`--thinking` que este cambio NO usa. |

### 6.2 Sondas manuales/de release (evidencia live 2026-12-28)

**Estado: 8/8 filas con evidencia live** (la evidencia previa de un turno real
y render Flet en taller se conserva; las 7 filas restantes se ejecutaron el
2026-12-28 en un servidor aislado). No se tocaron procesos del usuario, la DB
real de OpenCode, `data/api_state.db`, `data/api_tokens.db`, `sessions.json`,
`.env`, `bot.log` ni secretos.

**Aislamiento**: se levantó `opencode serve` v2.6.6 en un puerto loopback
efímero libre (p. ej. `59445`) con `XDG_DATA_HOME`/`XDG_CONFIG_HOME`/
`XDG_CACHE_HOME`/`XDG_STATE_HOME` redirigidos a `%TEMP%\opencode\v2-release-gate-probe*`,
contraseña temporal vía `OPENCODE_PASSWORD`, config mínima aislada y
`auth.json` copiado solo al directorio temporal (borrado al terminar). Los
puertos del usuario (`8000`, `4096`, `28894` con PID `4384`, `7437`) siguieron
escuchando con el mismo PID antes y después; el proceso hijo fue propio
(manager `owned=true`), el puerto aislado quedó libre al hacer `stop()` y el
directorio temporal se eliminó. Se usaron 5 turnos mínimos reales
(`deepseek/deepseek-flash`) en sesiones temporales.

| Sonda | Estado | Evidencia live (2026-12-28) |
|---|---|---|
| `opencode run --continue --session <id>` en sesión existente/inexistente | **PASS** | CLI contra el servidor aislado (`--server`): sesión existente `rc=0`, NDJSON con `type` `step_start`/`text`/`step_finish`, mismo `sessionID` y marcador presente; sesión inexistente `ses_...` `rc=0`, el ID parseado coincide con el solicitado, `GET /api/session/{id}` → `200` y texto con marcador. `parse_run_output` extrajo texto e ID en ambos casos (fallback crudo + regex cubierto por tests). |
| Bytes SSE reales (`GET /api/event`) | **PASS** | `200 text/event-stream`: 21 frames planos `data: {json}` delimitados por línea en blanco, 1 línea de comentario/heartbeat, 0 líneas `event:`, 21/21 JSON válidos; `server.connected` presente una vez (descartado por el normalizador). El parser tolera además envelope y `event:` opcional. |
| Un turno con `session.text.started/delta/ended`, `session.execution.*` y `session.idle` | **PASS** | Turno real: orden observado `execution.started` → `inbox.delivered` → `step.started/first-token` → `reasoning.started/delta x2` → `text.started` → `text.delta` → `reasoning.ended` → `text.delta` → `text.ended` → `step.streamed/ended` → `usage.updated` → `execution.succeeded`. `text.ended` llegó antes de `execution.succeeded`; reasoning se ignoró; texto final idéntico al marcador, deltas concatenados == texto final, `returncode=0`. Nuance: en este turno no se emitió `session.idle` dentro de 8.5 s posteriores al terminal; el backend terminó con `session.execution.succeeded` (la rama `session.idle` + reconciliación queda cubierta por fixtures/tests). |
| `GET /api/session/{id}/message` con `limit`/`order`/`cursor` | **PASS** | `limit=1&order=asc` → `200 {data,cursor:{previous,next}}`; siguiendo `cursor.next` se paginaron 5 mensajes crudos (1 por página, sin IDs duplicados, página final vacía). Normalización visible: 2 registros (`user`/`assistant`) de los 5 crudos (se filtran system/synthetic/idle); marcas `time.created` en ms (`>10^12`); `limit=999` devuelve los mismos 2 visibles. El cliente omite `order` al mandar cursor (cubierto por tests); join de historial `\n\n` en `_messages_from_server` fijado por tests. |
| Crear sesión + cambio de modelo/agente | **PASS** | `POST /api/session` devolvió id; `POST /api/session/{id}/model` → `204` y `POST /api/session/{id}/agent` (`{"agent":"general"}`) → `204`; `GET` posterior confirma `model={providerID:"deepseek",id:"deepseek-flash",variant:"default"}`, `agent="general"` y `location.directory` del workdir temporal; `prompt` viajó solo `{text}` (turno exitoso). Hallazgo corregido: el servidor normaliza la ausencia de variante a `"default"`; el cliente ahora trata ausencia/`default` como equivalentes para no reenviar `/model` en cada turno existente (test de regresión añadido). |
| `GET /api/session/{id}/permission` / `GET /api/permission/request?location[directory]=...` y reply | **PASS** | Prompt con `bash` en modo `ask` (comando inocuo `echo PERMISSION_PROBE_OK` en workdir temporal) generó `per_...` (`permission="shell"`, `resources=["echo ..."]`); ambos listados (sesión y location) incluyeron el id; reply `once` → `204` aceptado; reply duplicado devolvió `False` con HTTP `404` y `_tag="PermissionNotFoundError"`; id desconocido → `False`; listados posteriores vacíos; turno terminó con `PERMISSION_PROBE_OK`. Hallazgo corregido: los tags live v2.6.6 llevan sufijo `Error` (`LocationNotFoundError`/`PermissionNotFoundError`, también `SessionNotFoundError`); el cliente ahora los clasifica como `OpenCodeLocationNotFoundError`/`OpenCodePermissionNotFoundError` (tests de regresión añadidos) además de los tags OpenAPI sin sufijo. |
| `GET /api/provider` + `GET /api/model?types=chat` con `location[directory]` | **PASS** | Con `location[directory]` del workdir temporal: `200` con `location.directory` ecoado; la primera llamada inmediata tras el arranque devolvió listas vacías (catálogo perezoso), y ~0.5 s después `4` providers / `57` models. Filtro estricto del cliente: `51` modelos elegibles (mismos que el filtro del servidor) incluyendo `deepseek/deepseek-flash`, preservando el orden del servidor. Directorio inexistente → `404 _tag="LocationNotFoundError"`; tras el fix anterior el cliente lanza el error tipado y el catálogo cae al CLI (`opencode models --server ...` `rc=0`, 68 líneas, incluye `deepseek/deepseek-flash`), nunca a auth. |
| Spawn del propio servidor (`OPENCODE_SERVER_PORT` configurado) | **PASS** | Manager arrancó proceso propio (`owned=true`, PID propio distinto de `4384`) en puerto efímero con `OPENCODE_PASSWORD` temporal; `GET /api/info` sin auth → `401`, con Basic auth → `200` `version="2.6.6"`; DB aislada creada en el directorio temporal (`session_v2` con 4 sesiones de prueba). Nunca adoptó ni contactó el servicio de fondo del puerto `28894` (PID `4384` intacto). `opencode session list --format json --server <aislado>` con cwd `work_a` devolvió 3 sesiones de `work_a` y excluyó `work_b`; con cwd `work_b` devolvió solo la sesión de `work_b`. |

Racional del parser tolerante: el framing SSE real puede variar entre envelope
OpenAPI y JSON plano, y el orden exacto de `text.ended` vs `execution.*` puede
depender del proveedor; por eso la normalización acepta ambas formas, suprime
duplicados por `(assistantMessageID, ordinal)` y reconcilia estado en vez de
depender de una secuencia rígida. Las fixtures v2 y la suite de caracterización
fijan estas invariantes sin red.
