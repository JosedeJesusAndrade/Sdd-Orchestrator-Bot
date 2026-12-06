# Arquitectura objetivo: frontends como clientes de la API

- **Ámbito:** dirección de largo plazo de la capa de frontends.
- **Estado de este cambio (`bot-api`):** la API `/v1` **está implementada**; los frontends todavía no migran a ella.
- **Follow-on:** `frontends-as-api-clients` (documentado aquí, **no implementado** en este cambio).

## 1. Premisa

La API `/v1` es la **puerta de entrada del producto**. Todos los frontends serán, con el tiempo, clientes del mismo contrato HTTP/SSE:

- el **APK** es el cliente principal;
- **Telegram** es un cliente real;
- **Flet** es el taller de desarrollo (canario contra el contrato exacto del APK).

## 2. Estado actual y estado objetivo

Estado actual (después de `bot-api`):

```
                 ┌──────────────────────────────────────────────┐
  APK (futuro)   │  API /v1  (implementada, API_ENABLED OFF)     │
                 │    routers → CoreStack → engine (loopback)   │
  Telegram ─────▶│  PTB handler (in-process)  ──▶ CoreStack     │
  Flet     ─────▶│  Flet in-process           ──▶ CoreStack     │
                 └──────────────────────────────────────────────┘
```

- Telegram llama al `CoreStack` **in-process** (PTB).
- Flet llama al `CoreStack` **in-process**.
- La API `/v1` ya existe y habla con el mismo `CoreStack`, pero los frontends todavía **no** la usan.

Estado objetivo (`frontends-as-api-clients`):

```
  APK ─────────────┐
  Telegram ────────┤──HTTPS/SSE──▶  API /v1  ──▶  CoreStack  ──▶  engine (loopback)
  Flet (dev) ──────┘
```

- Los tres frontends son **clientes de la misma `/v1`**.
- No hay lógica de negocio duplicada por frontend: el contrato es uno solo.
- La API sigue siendo un **transporte delgado** sobre el mismo `CoreStack`.

## 3. Qué ya está listo

- Contrato estable de `/v1` (ver [`contract.md`](./contract.md)): endpoints, DTO, envelope de error, vocabulario SSE.
- Autenticación por pairing y tokens por dispositivo (ver [`pairing.md`](./pairing.md)).
- Despliegue con TLS en reverse proxy, API en loopback (ver [`tls-reverse-proxy.md`](./tls-reverse-proxy.md)).
- Resiliencia: el turno sobrevive a la desconexión; SSE con replay/`resync`; backpressure acotado.
- Observabilidad: request-id, línea `http_request`, eventos `sse_*`, `/metrics`, `/health` y `/ready`.

## 4. Qué hace `frontends-as-api-clients` (fuera de alcance aquí)

Este cambio **no** implementa el follow-on. Cuando se aborde, cubrirá:

- Migrar **Flet** de llamadas in-process a cliente HTTP/SSE de `/v1` (la Flet se vuelve el canario de desarrollo).
- Migrar **Telegram** a cliente de `/v1` donde aporte valor (manteniendo su UX de chat).
- Definir el cliente que consumirá el **APK**, reutilizando el mismo contrato y el flujo de pairing.
- Retirar gradualmente las rutas in-process redundantes, sin romper la compatibilidad de las claves `telegram:`/`flet:` existentes.

## 5. No-objetivos de este cambio (`bot-api`)

- Streaming token por token (v1 entrega progreso coalescido).
- La UI web y el código del APK.
- Multi-tenant/OAuth más allá de bearer + pairing.
- Cambiar la exposición del engine: permanece en loopback, solo para el bot (**D1**).
- Persistir el log de eventos entre reinicios (v1 resuelve con `resync`).

## 6. Endurecimiento hexagonal implementado (`hexagonal-hardening`)

El core ya cumple estos invariantes tras P1–P5, antes de que los frontends
migren a la API:

- **Pipeline único.** Telegram, la API y Flet entry a `PromptService.submit`
  (Telegram por `submit_active`, que resuelve la sesión activa y delega). No hay
  un camino corto por `execute`.
- **Límite GLOBAL.** `API_MAX_CONCURRENT_TURNS` es un techo **process-wide**
  compartido por todos los frontends; el límite efectivo es
  `min(configured, engine.supported_turns)`. El sub-cap por-cliente es opcional
  (default off) y no reduce el techo global.
- **API perezosa.** Con `API_ENABLED` apagado, `import bot` no carga
  `fastapi`/`uvicorn`/`api.*`; el transporte HTTP se importa en `_start_api()`
  solo cuando se enciende.
- **Puertos C3.** `SessionService`/`HealthService` reciben
  `fetch_sessions`/`session_stats`/`invalidate` por inyección;
  `ActiveTurnsSource` tipa el pull de `/metrics` y `EngineCapacitySource` oculta
  la lectura de capacidad. Infra se inyecta desde `composition`, nunca se
  importa en el cuerpo de los servicios.

```
  Telegram ─▶ submit_active ─┐
  API /v1  ─▶ submit ────────┼─▶ PromptService.submit ─▶ engine
  Flet     ─▶ submit ────────┘        (GLOBAL guard + pipeline)
```

## 7. Invariantes que el follow-on debe preservar

- **Un solo contrato:** los tres frontends hablan la misma `/v1`; no se bifurca por cliente.
- **Transporte delgado:** sin lógica de negocio en `api/`; cada ruta llama 1:1 a un método de servicio.
- **D1 intacta:** el engine OpenCode nunca se expone a los frontends.
- **Resiliencia:** el turno sobrevive a la desconexión; `resync` + reconciliación tras reinicio.
- **Aislamiento por dispositivo:** `api:{client_id}` por token.
