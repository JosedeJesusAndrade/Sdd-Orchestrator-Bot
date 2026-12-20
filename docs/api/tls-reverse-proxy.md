# TLS y reverse proxy

- **Ámbito:** exposición segura de la API `/v1` fuera del host.
- **Principio (D1):** el engine OpenCode permanece en loopback y solo lo toca el proceso API (`api_main.py`). El reverse proxy **nunca** publica el engine, solo la API del bot.

## 1. Postura de red

- La API bindea **loopback** por defecto: `API_HOST=127.0.0.1`.
- La API habla HTTP plano en ese socket; **TLS termina en el reverse proxy**.
- El cliente (APK, Telegram, Flet) se conecta por **HTTPS al proxy**; el proxy reenvía a la API por loopback.
- El puerto de la API (`API_PORT`, default `8000`) **no** se publica en la interfaz pública.

Flujo:

```
cliente ──HTTPS──▶ reverse proxy (Caddy/nginx) ──HTTP loopback──▶ 127.0.0.1:8000 (API)
                                                                       │
                                                                       ▼
                                                       engine OpenCode 127.0.0.1:4096 (solo API/api_main.py)
```

## 2. Requisitos previos

1. Configurar el bind loopback y el flag de readiness en `.env`:

   ```dotenv
   API_ENABLED=1
   API_HOST=127.0.0.1
   API_PORT=8000
   ```

   `api_main.py` siempre sirve `/v1`; `API_ENABLED=1` solo marca la API como habilitada en `/v1/ready` (`api_enabled`). Los clientes (bot y Flet) usan `API_BASE_URL` apuntando al proxy o túnel.

2. Un nombre DNS que resuelva al host del proxy y un certificado utilizable por el proxy (Let's Encrypt o corporativo).
3. Confirmar que la API responde en loopback (con `api_main.py` en ejecución como dueño del core, guard y motor):

   ```bash
   curl -s http://127.0.0.1:8000/v1/health
   # {"status":"ok","uptime":...,"version":"..."}
   ```

## 3. Caddy

Caddy gestiona el certificado y el redirect HTTP→HTTPS de forma automática.

```caddyfile
api.example.com {
    encode gzip

    # La API del bot, por loopback.
    reverse_proxy 127.0.0.1:8000
}
```

Con ese bloque, `https://api.example.com/v1/...` llega a la API. Caddy obtiene y renueva el certificado solo. El engine (`127.0.0.1:4096`) no se declara en ningún `reverse_proxy`, por lo que no queda expuesto.

## 4. nginx

nginx no gestiona certificados automáticamente; se asume un certificado ya emitido (por ejemplo con certbot) en `/etc/letsencrypt/live/api.example.com/`.

```nginx
server {
    listen 80;
    server_name api.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name api.example.com;

    ssl_certificate     /etc/letsencrypt/live/api.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/api.example.com/privkey.pem;

    # SSE: no bufferizar ni cerrar la conexión larga.
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_read_timeout 3600s;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

El `proxy_buffering off` y el `proxy_read_timeout` largo son importantes para `GET /v1/events` (stream SSE con heartbeats; ver [`contract.md`](./contract.md)).

## 5. Rutas abiertas y protegidas tras el proxy

- `GET /v1/health` es **abierta**: sirve para sondas de liveness del balanceador.
- `GET /v1/ready` y `GET /metrics` son **protegidas** (Bearer). Si las sondas de readiness de un balanceador las necesitan, evalúa abrir `/v1/ready` en una versión futura; en v1 requieren token.
- No publiques `/metrics` hacia Internet; restríngelo a la red de monitoreo.
- Los clientes se autentican con bearer: pairing para el APK (exchange-only en dispositivo) y el taller Flet (`api:{client_id}`), o tokens de chat provisionados por loopback para Telegram (`telegram:{chat_id}`).
- Restringe en el proxy las rutas de administración (`/v1/pairing/code`, `/v1/pairing/revoke`, `/v1/admin/chat-tokens`) para que solo se usen localmente; están pensadas para loopback directo.

## 6. Encabezados y SSE

- El proxy debe **no bufferizar** la respuesta de `/v1/events` (Caddy `flush_interval`/`encode` ya respeta streaming; en nginx usa `proxy_buffering off`).
- Reenvía `Authorization: Bearer ...` sin modificarlo.
- Reenvía `Last-Event-ID` para que el cliente pueda reanudar tras una reconexión.
- El fallback `?access_token=` (solo si `API_SSE_ALLOW_QUERY_TOKEN=1`) queda enmascarado en los logs; el mecanismo recomendado sigue siendo el header.

## 7. Verificación

```bash
# Liveness a través del proxy (sin token)
curl -s https://api.example.com/v1/health

# Readiness (requiere token) — 200 si listo, 503 si el engine no está sano
curl -s -H "Authorization: Bearer $TOKEN" https://api.example.com/v1/ready

# Stream (requiere token); debe mantener la conexión abierta y emitir heartbeats
curl -N -H "Authorization: Bearer $TOKEN" https://api.example.com/v1/events
```

## 8. Lo que NO se expone

- El engine OpenCode (`127.0.0.1:4096`) no se publica; solo el proceso API (`api_main.py`) lo consulta (D1).
- La API no bindea interfaces públicas: siempre `API_HOST=127.0.0.1`.

## 9. TLS del cliente, self-signed y truststore

- El cliente HTTP (`httpx`) usa verificación TLS estándar (almacén del sistema/`certifi`) y **nunca** desactiva la verificación: `verify=False`, `ssl._create_unverified_context`, `CERT_NONE` y `check_hostname = False` están prohibidos en el código cliente y un guard estático falla si aparecen.
- Un certificado **self-signed** o de CA propia **no valida por defecto** y no se acepta en silencio. Opciones soportadas:
  - publicar la API detrás del reverse proxy o túnel con certificado confiable (Let's Encrypt), recomendado;
  - instalar la CA en el almacén confiable del dispositivo/sistema (APK y taller);
  - en el taller de escritorio, usar `truststore` de forma opcional (no es dependencia obligatoria del proyecto) o configurar la CA del sistema.
- El APK exige URLs `https://` en onboarding/Ajustes (rechaza `http://` y loopback). El **cleartext** (`usesCleartextTraffic`) queda solo como build dev-only explícitamente documentado y nunca se habilita en producción.
- Guía de build, manifest y verificación en dispositivo: [`../flet-apk.md`](../flet-apk.md) (§5 red/TLS y §8 seguridad/release).
