# Validación de capacidad del motor

- **Ámbito:** arnés de concurrencia SOLO-server y degradación del límite efectivo.
- **Requisitos:** R-ENGINE-01 / R-ENGINE-02.
- **Herramienta:** `scripts/engine_validation.py`.

## 1. Qué valida y qué no

El motor OpenCode es el límite real de cuántos turnos pueden correr en paralelo.
El arnés valida esa capacidad de forma determinista:

- levanta **únicamente** el servidor OpenCode (`opencode serve`);
- **nunca** inicia el bot de Telegram ni la GUI de Flet;
- crea 1..N sesiones distintas en el **mismo workdir**;
- envía a cada sesión un prompt con un **marcador único**;
- comprueba, por turno: terminal dentro del timeout, texto final con su propio
  marcador y **ninguno** de los marcadores ajenos (sin texto cruzado).

Si el arnés no puede ejecutarse (sin binario, sin `OPENCODE_SERVER_PASSWORD`,
servidor que no arranca, o ni siquiera un turno completa), termina en **SKIP**.
Un SKIP **no** escribe veredicto y **no** baja el límite: se conserva el default
configurado. Nunca se anuncia paralelismo no comprobado.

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
| `ENGINE_HARNESS_MAX_N` | `3` | Nivel máximo a validar (acotado a `1-8` y al límite configurado). |
| `ENGINE_HARNESS_TIMEOUT` | `120` | Timeout por turno, segundos (mínimo `30`). |
| `ENGINE_HARNESS_MODEL` | `DEFAULT_MODEL` | Modelo a usar (`provider/model`). |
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
