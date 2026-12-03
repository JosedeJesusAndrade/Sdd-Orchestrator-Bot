# Flujo de pairing (alta de dispositivos)

- **Ámbito:** cómo un cliente obtiene un token bearer de larga vida y cómo se revoca.
- **Modelo:** código de un solo uso → canje → token por dispositivo → revocación.

## 1. Resumen del flujo

```
operador                      cliente (APK/Telegram/Flet)              bot/API
   │                                   │                                 │
   │ POST /v1/pairing/code (loopback)  │                                 │
   ├─────────────────────────────────────────────────────────────────────▶│
   │                                   │      código de 6 hex, TTL 300 s  │
   │◀─────────────────────────────────────────────────────────────────────┤
   │  entrega el código al cliente (log del bot / operador)              │
   │                                   │                                 │
   │                                   │ POST /v1/pairing/exchange {code} │
   │                                   ├────────────────────────────────▶│
   │                                   │      {token, client_id}         │
   │                                   │◀────────────────────────────────┤
   │                                   │  usa Bearer en /v1/...           │
   │                                   ├────────────────────────────────▶│
   │                                   │                                 │
   │ POST /v1/pairing/revoke {client_id} (loopback)                      │
   ├─────────────────────────────────────────────────────────────────────▶│
   │                                   │   (siguientes llamadas → 401)   │
```

## 2. Paso 1 — Solicitar un código

```bash
curl -s -X POST http://127.0.0.1:8000/v1/pairing/code
# {"code":"a1b2c3","expires_in":300}
```

- Solo se permite desde **loopback** (operador en el host). Desde otra interfaz responde `403 forbidden`.
- El código es `secrets.token_hex(3)` (6 caracteres hex): corto para leerlo de un log.
- **TTL:** `API_PAIRING_TTL` (default `300` segundos / 5 minutos).
- **Un solo uso:** se consume en el primer canje exitoso.
- **En memoria:** un reinicio del proceso invalida los códigos pendientes; se pide otro.

## 3. Paso 2 — Entregar el código

Por defecto, el código se entrega en el **log del bot** y en la respuesta del paso 1:

- El logregistra el evento `pairing_code_issued` con el código **enmascarado** (`mask_secret`), no en claro.
- El operador (o el cliente en el mismo host) lee el código de la respuesta de `POST /v1/pairing/code`.

La entrega por Telegram es una mejora opcional, fuera de v1.

## 4. Paso 3 — Canjear el código por un token

```bash
curl -s -X POST http://127.0.0.1:8000/v1/pairing/exchange \
  -H "Content-Type: application/json" \
  -d '{"code":"a1b2c3"}'
# {"token":"<bearer>","client_id":"4f9a2c1b7e03"}
```

- Ruta **abierta** (es el paso de arranque que produce el token).
- Un código desconocido, ya usado o expirado responde `401 unauthorized`.
- La respuesta incluye:
  - `token`: el bearer de larga vida. Se devuelve **una sola vez**; guárdalo en el almacén seguro del dispositivo.
  - `client_id`: identificador opaco del dispositivo (12 hex).

El servidor persiste **solo** `sha256(token)` en SQLite (`API_TOKENS_PATH`, default `data/api_tokens.db`), nunca el token en claro.

## 5. Paso 4 — Usar el token

```bash
curl -s http://127.0.0.1:8000/v1/status \
  -H "Authorization: Bearer <token>"
```

- Cada dispositivo tiene su propio `client_id`, que deriva una clave de conversación independiente `api:{client_id}`.
- Dos tokens producen dos conversaciones aisladas: el historial de un dispositivo no aparece en el otro.
- Las claves `telegram:` y `flet:` existentes no se tocan; las claves `api:{client_id}` son nuevas.

## 6. Paso 5 — Revocar un dispositivo

```bash
curl -s -X POST http://127.0.0.1:8000/v1/pairing/revoke \
  -H "Content-Type: application/json" \
  -d '{"client_id":"4f9a2c1b7e03"}'
# {"revoked":true}
```

- Solo desde **loopback** (operador). Desde otra interfaz responde `403`.
- Tras la revocación, ese token responde `401` de inmediato.
- `revoked=false` significa que no había una fila con ese `client_id`.

## 7. Propiedades del modelo de seguridad

| Propiedad | Comportamiento |
|---|---|
| Vida del código | `API_PAIRING_TTL`, default 300 s. |
| Reutilización del código | Bloqueada (un solo uso). |
| Almacenamiento del token | `sha256(token)` en SQLite; sin texto claro. |
| Tokens por dispositivo | Uno por canje; `client_id` distinto por dispositivo. |
| Aislamiento | `api:{client_id}` por dispositivo. |
| Revocación | `revoked=1`; `401` inmediato. |
| Persistencia | Los tokens sobreviven reinicios; los códigos pendientes no. |
| Rutas de administración | `code` y `revoke` restringidas a loopback. |
