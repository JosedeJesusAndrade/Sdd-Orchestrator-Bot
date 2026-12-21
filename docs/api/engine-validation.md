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

### 6.2 Sondas manuales/de release (requieren un turno real; no ejecutadas en P5)

No se ejecutaron turnos de modelo para no mutar sesiones del usuario. Se
documentan el comportamiento esperado y la evidencia que los fija (fixtures
herméticos + OpenAPI v2.6.6):

| Sonda | Comportamiento esperado |
|---|---|
| `opencode run --continue --session <id>` en sesión existente/inexistente | Continúa si existe o crea si falta; texto NDJSON `type=text` y error de nivel superior; el parser tolera variantes y cae a stdout crudo + regex `ses_...` si el framing cambia. |
| Bytes SSE reales (`GET /api/event`) | `data: {json}` con delimitadores en blanco, comentarios/heartbeat ignorados, `server.connected` descartado. El parser tolera JSON plano, envelope `{id?,event,data:string|object}` y `event:` opcional; no depende de un orden exacto. |
| Un turno con `session.text.started/delta/ended`, `session.execution.*` y `session.idle` | Solo texto visible; `text.ended` es autoritativo y los duplicados/tardíos se suprimen; el terminal sale de `execution.succeeded/failed/interrupted` y `session.idle` reconcilia contra `/api/session/active`. Reasoning/tool/step ignorados. |
| `GET /api/session/{id}/message` con `limit`/`order`/`cursor` | `{data,cursor}` normalizado a texto visible de usuario/asistente; `limit` acotado `1..200`; `order` se omite al mandar cursor; join de historial con `\n\n` y marcas ms. |
| Crear sesión + cambio de modelo/agente | `POST /api/session` y, si difieren, `POST /api/session/{id}/model` y `/agent` (204); `prompt` solo `{text}`; fallo de configuración es fatal y no envía prompt. |
| `GET /api/session/{id}/permission` / `GET /api/permission/request?location[directory]=...` y reply | Lista `{data: Permission.Request[]}`; reply `{decision, message?}` → `204` = aceptado; `404/409/400`/malformado = `false` fail-closed; un reply duplicado no resuelve dos veces; fallo transitorio de conexión reintenta una sola vez. |
| `GET /api/provider` + `GET /api/model?types=chat` con `location[directory]` | Filtro estricto (`enabled is True`, `status=="active"`, `type=="chat"`, `capabilities.output` contiene `text`) y orden del servidor; ruta 404 `LocationNotFound` cae al catálogo CLI, nunca a auth. |
| Spawn del propio servidor (`OPENCODE_SERVER_PORT` configurado) | Hijo con `OPENCODE_PASSWORD` resuelta y host/puerto configurados; nunca adopta el servicio en segundo plano del puerto 28894 ni conmuta puertos. |

Racional del parser tolerante: el framing SSE real puede variar entre envelope
OpenAPI y JSON plano, y el orden exacto de `text.ended` vs `execution.*` puede
depender del proveedor; por eso la normalización acepta ambas formas, suprime
duplicados por `(assistantMessageID, ordinal)` y reconcilia estado en vez de
depender de una secuencia rígida. Las fixtures v2 y la suite de caracterización
fijan estas invariantes sin red.
