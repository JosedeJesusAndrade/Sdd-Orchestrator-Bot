# Arquitectura objetivo: frontends como clientes de la API

- **Ámbito:** dirección de la capa de frontends y estado implementado.
- **Estado:** la API `/v1` y el split físico de dos procesos (`telegram-as-api-client`, P3) están implementados. `api_main.py` es el dueño único del core, del guard y del motor OpenCode; Flet y Telegram son clientes HTTP/SSE; `InProcessGateway` queda para pruebas, herramientas internas y rollback.
- **Pendiente:** el APK futuro y los follow-ons de la sección 5.

## 1. Premisa

La API `/v1` es la **puerta de entrada del producto**. Todos los clientes hablan el mismo contrato HTTP/SSE:

- el **APK** es el cliente futuro principal;
- **Telegram** es un cliente real;
- **Flet** es el taller de desarrollo (canario contra el contrato exacto del APK).

## 2. Estado actual (P3 implementado)

```
  APK futuro ──HTTP/SSE──┐
  Telegram   ──HTTP/SSE──┼──► API /v1 (api_main.py) ──► CoreStack ──► engine (loopback, solo API)
  Flet       ──HTTP/SSE──┘      core + guard + lifecycle del motor
```

- `api_main.py` es el único proceso que construye `CoreStack` (`build_prompt_stack()`), adquiere `SingleProcessGuard`, posee el lifecycle del servidor OpenCode y escribe `sessions.json`.
- `bot.py` es un cliente HTTP/SSE puro: PTB + `HttpGateway` por chat (token fijado a `telegram:{chat_id}`) + `TelegramEventPump`, `TelegramTurnRenderer` y `TelegramPermissionConsumer`. No importa el core, el guard ni el servidor HTTP y no toca el engine.
- `flet_app/main.py` es cliente HTTP/SSE con token de pairing (`api:{client_id}`) y no construye el core.
- `InProcessGateway` no forma parte del camino de producción.
- `API_ENABLED` es solo un flag de readiness reportado por `GET /v1/ready`; `api_main.py` siempre sirve `/v1`.

## 3. Qué ya está listo

- Contrato estable de `/v1` (ver [`contract.md`](./contract.md)): endpoints, DTOs de fuente única (`api/schemas.py`, re-exportados por `gateway/dto.py`), envelope de error y vocabulario SSE.
- Autenticación: pairing por dispositivo (`api:{client_id}`) y tokens por chat de Telegram (`telegram:{chat_id}`) emitidos por loopback admin/CLI (ver [`pairing.md`](./pairing.md)).
- Extras core-backed en `/v1`: transcripciones, pull requests y branch name, reset de sesión activa, workdir projects/switch y health snapshot. `/update` y `get_me` permanecen locales al proceso bot.
- Resiliencia: el turno sobrevive a la desconexión; SSE con replay/`resync` y `Last-Event-ID`; el bot reconcilia turnos en curso/terminales al reiniciar sin reenviar el prompt; permisos por conversación vía `SessionConvIndex` (sin broadcast entre chats).
- Despliegue con TLS en reverse proxy y API en loopback (ver [`tls-reverse-proxy.md`](./tls-reverse-proxy.md)).
- Observabilidad: request-id, línea `http_request`, eventos `sse_*`, `/metrics`, `/health` y `/ready`.

## 4. Implementación de frontends como clientes de la API

- **Telegram:** migrado a cliente HTTP/SSE con token por chat, pump SSE con reconciliación, renderer por edición, permisos por chat y voz por upload (`/v1/transcriptions`). Conserva PTB, comandos, inline keyboards y copy propio.
- **Flet:** cliente HTTP/SSE con pairing por loopback y `api:{client_id}`.
- **InProcessGateway:** se conserva para pruebas, herramientas internas y rollback, con paridad de DTOs y errores respecto de `HttpGateway`.
- **Pendiente:** implementar el APK sobre el mismo contrato y flujo de pairing.

## 5. No-objetivos vigentes

- Streaming token por token (v1 entrega progreso coalescido).
- La UI web y el código del APK.
- Multi-tenant/OAuth más allá de bearer + pairing/tokens por chat.
- Exponer el engine: permanece en loopback y solo lo toca `api_main.py` (**D1**).
- Persistir el log de eventos entre reinicios (v1 resuelve con `resync` y reconciliación).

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
  Flet             ─▶ HttpGateway ──┼─▶ API /v1 ─▶ PromptService.submit ─▶ engine
  APK futuro       ─▶ HttpGateway ──┘             (GLOBAL guard + pipeline)
```

## 7. Invariantes que deben preservarse

- **Un solo contrato:** todos los frontends hablan la misma `/v1`; no se bifurca por cliente (las diferencias de copy/UI las resuelve el frontend).
- **Transporte delgado:** sin lógica de negocio en `api/`; cada ruta llama 1:1 a un método de servicio.
- **D1 intacta:** el engine OpenCode nunca se expone a los frontends y solo lo consume `api_main.py`.
- **Resiliencia:** el turno sobrevive a la desconexión; `resync` + reconciliación tras reinicio.
- **Aislamiento por token:** `api:{client_id}` por dispositivo y `telegram:{chat_id}` por chat; la identidad se deriva solo del bearer y los headers de delegación se ignoran.
- **Escritor único:** solo `api_main.py` toca `SessionStore`/`sessions.json` y el motor; los clientes no abren el store.
