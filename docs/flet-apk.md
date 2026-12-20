# Cliente APK Android (Flet)

- **Ámbito:** cliente APK Android del producto (`flet_app` compartido), su build, red, almacenamiento, emparejamiento fuera de banda y ciclo de vida.
- **Estado:** el APK es el cliente principal y comparte el mismo código `flet_app` que Flet desktop/web (sin fork). La compilación/empaquetado real con `flet build apk`/`aab` **no se ejecuta en CI**; este documento describe precondiciones, comandos y checklist manual.
- **Alcance de este SDD:** código compartido de la app y precondiciones documentadas/configuradas; no se asume Flutter ni Android SDK en CI y no se versionan keystores ni tokens.

## 1. `flet run --android` frente a APK empaquetado

| Modo | Dónde corre Python | Qué hace | Uso |
|---|---|---|---|
| `flet run --android flet_app/main.py` | En la PC (servidor de desarrollo Flet) | Levanta un servidor de desarrollo y el dispositivo Android actúa como visor de la app Flet | Desarrollo/canario contra la API |
| APK construido con `flet build apk` | En el dispositivo (`serious_python`) | La app empaquetada incluye Python y las dependencias; no necesita la PC como servidor de desarrollo | Cliente principal en uso real |

La lógica de render, streaming (`turn.delta`/`turn.text`/terminales), idempotencia y throttle `FLET_STREAM_MAX_FPS` es la misma en ambos modos; solo cambia el runtime.

## 2. Cómo funciona `flet build apk` / `flet build aab`

- `flet build apk`/`aab` genera un proyecto Flutter en `build/flutter` (template Flutter + plugin Flet/`serious_python`).
- Empaqueta la app Python con `serious_python package`: Python y `site-packages` viajan como assets dentro del paquete Android. En Android se lleva un `app.zip` que se descomprime una sola vez (version-keyed) en el directorio de archivos de la app en el primer arranque.
- Las dependencias se resuelven desde `pypi.org` y `pypi.flet.dev`; el entorno de build debe tener acceso a ambos.
- `flutter build` (lanzado por Flet) produce el APK o AAB. El directorio `build/` es generado y desechable.

## 3. Prerrequisitos y build manual

Precondiciones locales (fuera de CI):

- Flet CLI (`flet==1.0.3` en el extra `gui`).
- Flutter SDK y Android SDK (con platform/build-tools y un JDK compatible). Verifica el entorno con `flutter doctor`.
- Acceso a `pypi.org` y `pypi.flet.dev` para resolver dependencias al empaquetar.

Ejemplos de build (ejecutar desde la raíz del repo):

```bash
# APK por ABI (un APK por arquitectura; reduce tamaño)
flet build apk --split-per-abi \
  --product "Sdd Orchestrator" \
  --org "com.example" \
  --bundle-id "com.example.sddorchestrator" \
  --build-number 1 \
  --build-version 1.0.0

# AAB para publicación
flet build aab \
  --product "Sdd Orchestrator" \
  --org "com.example" \
  --bundle-id "com.example.sddorchestrator"
```

- `--split-per-abi` también puede declararse en `pyproject.toml` con `[tool.flet.android] split_per_abi = true`; la bandera CLI tiene prioridad.
- `--product`, `--org` y `--bundle-id` definen metadatos; `--build-number` y `--build-version` fijan la versión.
- Permisos extra con `[tool.flet.android.permission]` en `pyproject.toml` o `--android-permissions` en la CLI. `INTERNET` es permiso default de Flet. Voz/micrófono (`RECORD_AUDIO`) queda para un seguimiento futuro, fuera de alcance hoy.
- Firma con `--android-signing-key-*` (por ejemplo `--android-signing-key-store`, `--android-signing-key-store-password`, `--android-signing-key-alias`, `--android-signing-key-password`) o variables de entorno equivalentes (`FLET_ANDROID_SIGNING_*`). El keystore y las contraseñas viven **fuera del repositorio**; nunca se commitean.
- `flet clean` borra los artefactos temporales de `build/` (incluido `build/flutter`).

**CI:** `flet build apk` no se ejecuta en CI. La verificación de este cambio es estática/documental (doc presente, secciones requeridas, sin keystores ni secretos versionados) y no asume Flutter/Android SDK.

## 4. Almacenamiento en el dispositivo

- En el APK empaquetado el **directorio de la app/bundle es de solo lectura**. Nunca se escriben tokens, estado ni cursor ahí.
- El directorio de trabajo actual (`cwd`) es un directorio privado escribible expuesto por Flet mediante variables de entorno:
  - `FLET_APP_STORAGE_DATA`: datos durables (token, estado, cursor).
  - `FLET_APP_STORAGE_CACHE`: caché regenerable (puede ser purgada por el sistema).
  - `FLET_APP_STORAGE_TEMP`: temporal desechable.
- En desarrollo con `flet run`, Flet usa `<project>/.flet/storage/data` (no el bundle).
- Resolución de rutas (`gateway/auth.py`):
  - `resolve_token_path()`: si `FLET_APP_STORAGE_DATA` está definido y no vacío, devuelve `<storage>/flet_client.json`; si no, usa el fallback de desarrollo `cwd/data/flet_client.json` (`DEFAULT_TOKEN_PATH`).
  - `resolve_client_state_path()`: `<storage>/flet_client_state.json` o fallback dev `cwd/data/flet_client_state.json`.
- Archivos:
  - `flet_client.json`: token bearer y `client_id` del pairing.
  - `flet_client_state.json`: cursor persistido (`last_event_id`) para replay en arranque en frío y envío pendiente (`client_msg_id`, texto y sesión) para reintento idempotente.
- La escritura es atómica (temporales → `replace`) y crea el directorio padre si falta. Un archivo corrupto o ausente se trata como estado vacío (arranque normal + reconciliación REST).
- No se commitean tokens ni archivos `flet_client*.json`; en el dispositivo viven únicamente en almacenamiento escribible.

## 5. Red y cleartext

- `API_BASE_URL` debe apuntar a una dirección **alcanzable desde el dispositivo**:
  - IP de la LAN del host que ejecuta la API (por ejemplo `http://192.168.1.20:8000`), o
  - URL TLS pública/túnel/reverse proxy (por ejemplo `https://mi-tunel.example.com`).
- **Nunca** uses `127.0.0.1` en el APK: en el dispositivo apunta al propio dispositivo, no a la PC.
- `--base-url` de `flet build` es para el **hosting web** de la app (assets/URL base del servidor web de Flet), **no** es la URL de la API. La URL de la API se configura con `API_BASE_URL`.
- `INTERNET` es permiso default de Flet en el manifest Android. Permisos adicionales se declaran con `[tool.flet.android.permission]` o `--android-permissions`.
- HTTP en claro está bloqueado por defecto en Android. Solo como excepción de desarrollo/LAN se puede habilitar con:

  ```toml
  [tool.flet.android.manifest_application]
  usesCleartextTraffic = "true"
  ```

  En producción se prefiere TLS (reverse proxy/túnel; ver [`api/tls-reverse-proxy.md`](./api/tls-reverse-proxy.md)). `pyproject.toml` mantiene esta configuración **comentada** como ejemplo para no habilitar cleartext por defecto; descomentar solo en el entorno de desarrollo/LAN que lo requiera.

## 6. Emparejamiento fuera de banda

- `POST /v1/pairing/code` es **solo loopback/admin** del host del servidor. En el APK Python corre en el dispositivo y no puede alcanzar ese loopback; el dispositivo **no** llama a `/v1/pairing/code`.
- Flujos válidos para el APK:
  1. **Canje fuera de banda:** el operador genera el código en el servidor (loopback), lo entrega por un canal externo y el dispositivo canjea el código con `POST /v1/pairing/exchange` en la API remota (LAN/TLS), obteniendo `{token, client_id}`. La app guarda el token en `FLET_APP_STORAGE_DATA/flet_client.json`.
  2. **Token pre-provisionado:** el operador provisiona `{token, client_id}` y lo deja preseed en `flet_client.json` dentro del almacenamiento escribible del dispositivo antes del arranque.
- `prepare_client` carga primero el token desde el almacén; si existe, no intenta pairing interactivo. No se debe llamar a `PairingClient.request_code()` desde el APK remoto (el endpoint loopback-only no es alcanzable).
- La UI de provisioning en dispositivo (pegar código/token o QR) queda como seguimiento/precondición del APK; no bloquea el backend ni el streaming.

## 7. Ciclo de vida, reconexión y reintento idempotente

- **Resume:** Flet 1.0.3 expone `page.on_app_lifecycle_state_change` con `ft.AppLifecycleStateChangeEvent.state == ft.AppLifecycleState.RESUME`; `flet_app/main.py` conecta `RESUME` a `pump.trigger_reconnect()` para reconectar sin abortar el turno.
- **Cambio de red/error de stream:** el pump reconecta con `Last-Event-ID` (replay durable si el ID sigue retenido, o `resync` `expired`/`unknown` → reconciliación REST/`turn.text`). El turno en vuelo se observa vía `turn.text`/estado.
- **Arranque en frío:** `flet_app/main.py` carga el cursor persistido (`last_event_id`) desde `LocalClientStateStore` y crea el pump con `initial_last_event_id`. Si existe, reconecta con replay o `resync` según retención; si no existe, arranca en vivo (`None`) y reconcilia estado/historial por REST sin duplicar turnos.
- **Reintento idempotente:** `client_msg_id_for_send()` reutiliza el `client_msg_id` del envío lógico pendiente (mismo texto/sesión) tras un fallo de transporte/red; al aceptar el envío se limpia el pendiente. Un texto distinto genera un id nuevo. Reintentar con el mismo `client_msg_id` devuelve el mismo `turn_id`/estado y no crea un segundo turno (reserva atómica persistente en `API_STATE_DB`).
- **Fallback:** si en una versión futura de Flet no existiera el hook de lifecycle, la reconexión por error/cierre del stream con backoff y el arranque en frío con cursor persistido siguen cubriendo resume/caída de red.

## 8. Checklist manual de precondiciones y verificación

- [ ] `docs/flet-apk.md` existe y describe build, red/cleartext/TLS, `INTERNET`, almacenamiento, pairing fuera de banda y lifecycle.
- [ ] `pyproject.toml` no habilita `usesCleartextTraffic` por defecto (solo ejemplo comentado).
- [ ] No hay keystores (`*.jks`, `*.keystore`, `*.p12`) ni tokens commiteados en el repo.
- [ ] `API_BASE_URL` del APK apunta a IP LAN o URL TLS, nunca a `127.0.0.1`.
- [ ] El token del dispositivo se obtiene vía `/v1/pairing/exchange` fuera de banda o preseed en `FLET_APP_STORAGE_DATA/flet_client.json`; no se llama a `/v1/pairing/code` desde el dispositivo.
- [ ] `FLET_APP_STORAGE_DATA` se usa para token/estado/cursor; el bundle de la app permanece solo lectura.
- [ ] `flet build apk --split-per-abi` (o `flet build aab`) se ejecutó manualmente con Flutter/Android SDK y firma con secretos fuera del repo.
- [ ] `flet build apk` no forma parte de CI; la verificación automática es estática/documental.
- [ ] En desarrollo/LAN con HTTP en claro se habilitó cleartext de forma explícita y temporal; en producción se usa TLS.
- [ ] Prueba manual en dispositivo: streaming con throttle `FLET_STREAM_MAX_FPS`, `turn.text` final, resume con `Last-Event-ID` (replay o resync) y reintento con el mismo `client_msg_id` sin duplicar turno.
