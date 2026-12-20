# Arquitectura objetivo: frontends como clientes de la API

- **Ámbito:** dirección de la capa de frontends y estado implementado.
- **Estado:** la API `/v1` y el split físico de dos procesos (`telegram-as-api-client`, P3) están implementados. `api_main.py` es el dueño único del core, del guard y del motor OpenCode; el APK (interfaz principal, mismo código `flet_app`), el taller Flet desktop/web (dev-only) y Telegram (fallback sin VPS) son clientes HTTP/SSE; `InProcessGateway` queda para pruebas, herramientas internas y rollback. G3 (streaming incremental `turn.delta`) y la persistencia SQLite de idempotencia y event-log SSE durable están implementados.
- **Jerarquía de clientes:** APK principal / taller dev-only / Telegram fallback, con layout Opción 1 (shim raíz `main.py` + `[tool.flet]`, sin reestructurar); decisión y rechazos en el [ADR 0003](../adr/0003-apk-first-workshop-telegram.md).
- **Pendiente:** F8 multi-tenant por `cid` y los follow-ons de la sección 5. El APK se compila fuera de CI (checklist en [`../flet-apk.md`](../flet-apk.md)).

## 1. Premisa

La API `/v1` es la **puerta de entrada del producto**. Todos los clientes hablan el mismo contrato HTTP/SSE:

- el **APK** es la interfaz principal y única real (mismo código `flet_app`; Python en el dispositivo);
- **Flet desktop/web** es el taller de desarrollo **dev-only** (canario contra el contrato exacto del APK, `run_workshop.bat`/`FLET_APP_RUNTIME=workshop`); comparte `flet_app` con el APK y solo cambia el runtime (Python en la PC frente al dispositivo, `flet run --android` como visor remoto);
- **Telegram** es el fallback sin VPS sobre el mismo `/v1` (cliente HTTP/SSE real con token por chat).

## 2. Estado actual (P3 implementado)

```
  APK principal (flet_app) ──HTTP/SSE──┐
  Taller Flet dev-only     ──HTTP/SSE──┼──► API /v1 (api_main.py) ──► CoreStack ──► engine (loopback, solo API)
  Telegram (fallback)      ──HTTP/SSE──┘      core + guard + lifecycle del motor
```

- `api_main.py` es el único proceso que construye `CoreStack` (`build_prompt_stack()`), adquiere `SingleProcessGuard`, posee el lifecycle del servidor OpenCode y escribe `sessions.json`.
- `bot.py` es un cliente HTTP/SSE puro: PTB + `HttpGateway` por chat (token fijado a `telegram:{chat_id}`) + `TelegramEventPump`, `TelegramTurnRenderer` y `TelegramPermissionConsumer`. No importa el core, el guard ni el servidor HTTP y no toca el engine.
- `flet_app/main.py` es cliente HTTP/SSE con token de pairing (`api:{client_id}`) y no construye el core; Flet desktop/web y el APK comparten ese mismo código. En el APK, Python corre en el dispositivo y el directorio de la app es de solo lectura: token, estado y cursor viven bajo `FLET_APP_STORAGE_DATA` (fallback dev `cwd/data/flet_client.json`).
- `InProcessGateway` no forma parte del camino de producción.
- `API_ENABLED` es solo un flag de readiness reportado por `GET /v1/ready`; `api_main.py` siempre sirve `/v1`.

## 3. Qué ya está listo

- Contrato estable de `/v1` (ver [`contract.md`](./contract.md)): endpoints, DTOs de fuente única en el leaf `contracts/schemas.py` (re-exportados por `api/schemas.py` y `gateway/dto.py`), envelope de error y vocabulario SSE.
- Autenticación: pairing por dispositivo (`api:{client_id}`) exchange-only para el APK + taller, y tokens por chat de Telegram (`telegram:{chat_id}`) emitidos por loopback admin/CLI (ver [`pairing.md`](./pairing.md)).
- Extras core-backed en `/v1`: transcripciones, pull requests y branch name, reset de sesión activa, workdir projects/switch y health snapshot. `/update` y `get_me` permanecen locales al proceso bot.
- Resiliencia: el turno sobrevive a la desconexión; SSE con replay durable desde SQLite, `resync` (`expired`/`unknown`/`overflow`/`backpressure`) y `Last-Event-ID`; el event-log y la idempotencia persisten entre reinicios (`API_STATE_DB`, single-writer, fail-open); el bot reconcilia turnos en curso/terminales al reiniciar sin reenviar el prompt; permisos por conversación vía `SessionConvIndex` (sin broadcast entre chats).
- Streaming incremental aditivo: `turn.delta` solo con texto visible (`kind="text"`), efímero (sin ring/DB/replay), `seq` por turno y coalescing `API_STREAM_DELTA_FLUSH_MS`; `turn.text` sigue siendo la fuente autoritativa y `turn.progress`/terminales conservan su semántica.
- Clientes con throttle: Flet/APK comparten `flet_app` (`FLET_STREAM_MAX_FPS`) y Telegram edita con `TELEGRAM_STREAM_EDIT_INTERVAL_S` sin borrar mensajes ante fallos transitorios.
- Despliegue con TLS en reverse proxy y API en loopback (ver [`tls-reverse-proxy.md`](./tls-reverse-proxy.md)).
- Observabilidad: request-id, línea `http_request`, eventos `sse_*`, `/metrics`, `/health` y `/ready`.
- Documentación APK: build, red/cleartext/TLS, almacenamiento y pairing fuera de banda en [`../flet-apk.md`](../flet-apk.md).

## 4. Implementación de frontends como clientes de la API

- **Telegram:** migrado a cliente HTTP/SSE con token por chat, pump SSE con reconciliación, renderer por edición, permisos por chat y voz por upload (`/v1/transcriptions`). Conserva PTB, comandos, inline keyboards y copy propio.
- **Flet desktop/web y APK:** mismo código `flet_app` sin fork, cliente HTTP/SSE con pairing (`/v1/pairing/exchange` o token pre-provisionado) e identidad `api:{client_id}`. El APK es el producto principal y añade onboarding/Ajustes in-app, almacenamiento escribible (`FLET_APP_STORAGE_DATA`) y reconexión de ciclo de vida (resume/cold start con `Last-Event-ID` y reintento con el mismo `client_msg_id`); build real fuera de CI. El taller Flet desktop/web es dev-only (`FLET_APP_RUNTIME=workshop`/`run_workshop.bat`) y conserva `.env`/loopback.
- **Telegram:** fallback sin VPS sobre `/v1`; sin cambios de contrato.
- **InProcessGateway:** se conserva para pruebas, herramientas internas y rollback, con paridad de DTOs y errores respecto de `HttpGateway`.
- **Pendiente:** F8 multi-tenant por `cid` y pairing por QR (la UI de onboarding/Ajustes del APK ya existe sobre el mismo contrato).

## 5. No-objetivos vigentes

- G3 token streaming y persistencia del event-log/idempotencia **ya están implementados** (`turn.delta` aditivo efímero, no token-por-token sin coalescing; replay durable y reserva atómica persistida). Lo que queda fuera es cambiar las garantías de terminales o `turn.text` como fuente autoritativa.
- UI web dedicada y compilación/empaquetado real del APK en CI (`flet build apk`, firma, Flutter/Android SDK); el APK comparte `flet_app` y su checklist está en [`../flet-apk.md`](../flet-apk.md). Reestructurar a `clients/` o mover paquetes es follow-up (ver ADR 0003).
- No-objetivos diferidos de `apk-build-readiness` (D14): C/E (split cliente-only/staging build dir), QR pairing, token en Keystore nativo, `RECORD_AUDIO`/voz/adjuntos, OAuth/SSO, F8, Loki/Sentry, CA custom automatizada, assets propios y `extract_packages`; lista completa en el [ADR 0003](../adr/0003-apk-first-workshop-telegram.md).
- Multi-tenant/OAuth y F8 multi-tenant por `cid` (diferido) más allá de bearer + pairing/tokens por chat; rate limiting, Loki/Sentry y optimizaciones opcionales de la pirámide.
- Exponer el engine: permanece en loopback y solo lo toca `api_main.py` (**D1**).
- Store multi-escritor o multi-proceso: la persistencia SQLite sigue siendo single-writer (WAL + `busy_timeout`, serializada en un executor de un hilo).

## 6. Endurecimiento hexagonal implementado

- **Pipeline único.** Todos los clientes entran por `/v1` y `PromptService.submit`
  (Telegram/Flet mediante `submit_active` cuando omiten sesión, que resuelve la
  sesión activa y delega). No hay un camino corto por `execute`.
- **Límite GLOBAL.** `API_MAX_CONCURRENT_TURNS` es un techo **process-wide** del
  proceso API compartido por todos los clientes; el límite efectivo es
  `min(configured, engine.supported_turns)`. El sub-cap por-cliente es opcional
  (default off) y no reduce el techo global.
- **Separación física.** `bot.py` no importa el core, el guard ni internals de
  `api.*`; `api_main.py` no importa Telegram ni Flet; `gateway/http.py` no
  importa `services`/`api`/`opencode`.
- **Puertos C3.** `SessionService`/`HealthService` reciben
  `fetch_sessions`/`session_stats`/`invalidate` por inyección;
  `ActiveTurnsSource` tipa el pull de `/metrics` y `EngineCapacitySource` oculta
  la lectura de capacidad. Infra se inyecta desde `composition`, nunca se
  importa en el cuerpo de los servicios.

```
  Telegram (bot.py) ─▶ HttpGateway ─┐
  Flet / APK        ─▶ HttpGateway ──┼─▶ API /v1 ─▶ PromptService.submit ─▶ engine
  (mismo flet_app)  ─▶ HttpGateway ──┘             (GLOBAL guard + pipeline)
```

## 7. Invariantes que deben preservarse

- **Un solo contrato:** todos los frontends hablan la misma `/v1`; no se bifurca por cliente (las diferencias de copy/UI las resuelve el frontend).
- **Transporte delgado:** sin lógica de negocio en `api/`; cada ruta llama 1:1 a un método de servicio.
- **D1 intacta:** el engine OpenCode nunca se expone a los frontends y solo lo consume `api_main.py`.
- **Resiliencia:** el turno sobrevive a la desconexión; replay durable desde el event-log persistente si el `Last-Event-ID` está retenido y `resync` (`expired`/`unknown`) + reconciliación si expiró o es desconocido; la idempotencia persistente evita doble submit tras reinicio.
- **Aislamiento por token:** `api:{client_id}` por dispositivo y `telegram:{chat_id}` por chat; la identidad se deriva solo del bearer y los headers de delegación se ignoran.
- **Escritor único:** solo `api_main.py` toca `SessionStore`/`sessions.json` y el motor; los clientes no abren el store.
