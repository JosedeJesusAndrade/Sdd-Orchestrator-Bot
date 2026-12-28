# Cliente APK Android (Flet)

- **Ámbito:** cliente APK Android del producto (`flet_app` compartido), su build, red, almacenamiento, emparejamiento fuera de banda y ciclo de vida.
- **Estado:** el APK es la interfaz **principal y única real** y comparte el mismo código `flet_app` que el taller de desarrollo Flet desktop/web (dev-only, sin fork). La compilación/empaquetado real con `flet build apk`/`aab` **no se ejecuta en CI**; este documento describe precondiciones, comandos y checklist manual.
- **Jerarquía de clientes:** APK Android = producto; taller Flet desktop/web = dev-only (`run_workshop.bat` / `FLET_APP_RUNTIME=workshop`, conserva `.env`/loopback); Telegram = fallback sin VPS. La decisión de layout (Opción 1: shim raíz `main.py` + `[tool.flet]`, sin reestructurar) y la taxonomía están en el [ADR 0003](./adr/0003-apk-first-workshop-telegram.md).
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

- **Entry raíz:** `main.py` en la raíz del repo (shim delgado que delega en `flet_app.main` y ejecuta `ft.run(main)`). Flet 1.0.3 exige `<stem>.py` en la raíz del `package_app_path`; `main.py` está en `py-modules` y no se mueve ni renombra `flet_app/`, `gateway/`, `services/`, `core_config.py`, `utils/` ni `locales/`.
- **Python 3.13** (`--python-version 3.13`), alineado con el `.venv` de desarrollo; `requires-python` del proyecto sigue siendo `>=3.11`.
- **Flet CLI del `.venv`:** `.venv\Scripts\flet.exe` con `flet==1.0.3` (extras `gui`/`workshop`). **No** uses el `flet` global del `PATH` (puede ser 0.82.2, incompatible con este build).
- **Flutter 3.44.8** (la versión con la que Flet 1.0.3 fue probado), **JDK 17** y **Android SDK** (platform/build-tools). Verifica el entorno con `flutter doctor`.
- Acceso a `pypi.org` y `pypi.flet.dev` para resolver dependencias al empaquetar.

Configuración de build en `pyproject.toml` (ya activa; no hace falta repetirla en la CLI):

- `[tool.flet]`: `org = "com.sddorchestrator"`, `product = "SDD Orchestrator"`, `bundle_id = "com.sddorchestrator.app"`, `artifact = "sdd-orchestrator"`, `build_number = 1`; la versión (`build_version`) sale de `[project].version` (`0.1.0`).
- `[tool.flet.android]`: `dependencies = ["flet==1.0.3"]` (Flet no autoagrega `flet` si `[project].dependencies` no está vacío) y `split_per_abi = true`.
- `[tool.flet.flutter.pubspec.dependency_overrides]`: `jni = "^1.3.0"` (corrige el `jni: 1.0.0` de la plantilla Flet 1.0.3).
- `[tool.flet.android.manifest_application]`: `allowBackup = "false"` (string; verificar en el manifest del APK).
- `[tool.flet.app].exclude`: lista exacta de rutas relativas (sin globs): `api`, `api_main.py`, `bot.py`, `telegram_config.py`, `frontends`, `handlers`, `opencode`, `persistence`, `data`, `tmp`, `tests`, `docs`, `examples`, `scripts`, `requirements.txt`, `uv.lock`, `sdd_orchestrator_telegram_bot.egg-info`, `pyproject.toml`, `README.md`, `DOCUMENTACION.md`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`, `NOTICE`, launchers `.bat`, `.env*`, `sessions.json*` fijos (`sessions.json`, `.bak`, `.lock`), `sessions.example.json`, `bot.log` y rotaciones `bot.log.1..3`. Flet 1.0.3 no soporta globs en `exclude`.
- **Assets:** no hay `assets/` propio; aplican el icono y splash **default** de Flet (no bloquean el build). Si más adelante se aporta branding, van en `assets/icon.png`/splash.

Ejemplos de build (ejecutar desde la raíz del repo con el `flet.exe` del `.venv`):

```powershell
# APK por ABI (un APK por arquitectura; reduce tamaño)
.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13

# AAB para publicación
.venv\Scripts\flet.exe build aab --python-version 3.13
```

- `--split-per-abi` también puede declararse en `pyproject.toml` con `[tool.flet.android] split_per_abi = true`; la bandera CLI tiene prioridad.
- `--product`, `--org` y `--bundle-id` pueden pasarse por CLI, pero la config activa de `[tool.flet]` ya define la identidad; `--build-number` y `--build-version` pueden sobrescribir la versión de `pyproject.toml`.
- **Permisos:** no se añaden permisos extra; `[tool.flet.android.permission]` y `--android-permissions` no se usan. `INTERNET` es el permiso default de Flet y los defaults de plataforma/plugins (`ACCESS_NETWORK_STATE`, androidx) no son peligrosos. Voz/micrófono (`RECORD_AUDIO`), cámara, ubicación y almacenamiento quedan fuera de alcance hoy.
- **Firma:** debug solo para desarrollo; release con `--android-signing-key-*` (por ejemplo `--android-signing-key-store`, `--android-signing-key-store-password`, `--android-signing-key-alias`, `--android-signing-key-password`) o variables de entorno equivalentes (`FLET_ANDROID_SIGNING_*`). El keystore y las contraseñas viven **fuera del repositorio**; nunca se commitean (ver sección 8.2).
- `flet clean` borra los artefactos temporales de `build/` (incluido `build/flutter`).

**CI:** `flet build apk` no se ejecuta en CI. La verificación de este cambio es estática/documental (doc presente, secciones requeridas, sin keystores ni secretos versionados) y no asume Flutter/Android SDK.

## 4. Almacenamiento en el dispositivo

- En el APK empaquetado el **directorio de la app/bundle es de solo lectura**. Nunca se escriben tokens, estado ni cursor ahí.
- El directorio de trabajo actual (`cwd`) es un directorio privado escribible expuesto por Flet mediante variables de entorno:
  - `FLET_APP_STORAGE_DATA`: datos durables (token, estado, cursor).
  - `FLET_APP_STORAGE_CACHE`: caché regenerable (puede ser purgada por el sistema).
  - `FLET_APP_STORAGE_TEMP`: temporal desechable.
- En el taller de desarrollo con `flet run`, Flet usa `<project>/.flet/storage/data` (no el bundle). `flet run` es un flujo **solo de taller**: usa `run_workshop.bat` (define `FLET_APP_RUNTIME=workshop`) para conservar `.env`/loopback; sin esa variable y con variables de storage, la app cae en modo APK (fail-closed).
- Resolución de rutas (`gateway/auth.py`, `gateway/client_config.py`):
  - `resolve_token_path()`: si `FLET_APP_STORAGE_DATA` está definido y no vacío, devuelve `<storage>/flet_client.json`; si no, usa el fallback de desarrollo `cwd/data/flet_client.json` (`DEFAULT_TOKEN_PATH`).
  - `resolve_client_state_path()`: `<storage>/flet_client_state.json` o fallback dev `cwd/data/flet_client_state.json`.
  - `resolve_config_path()`: `<storage>/flet_client_config.json` o fallback dev `data/flet_client_config.json`.
- Archivos:
  - `flet_client.json`: token bearer y `client_id` del pairing.
  - `flet_client_config.json`: URL base de la API configurada en onboarding/Ajustes (`{"api_base_url": "..."}`; sin secretos).
  - `flet_client_state.json`: cursor persistido (`last_event_id`) para replay en arranque en frío y envío pendiente (`client_msg_id`, texto y sesión) para reintento idempotente.
- La escritura es atómica (temporales → `replace`) y crea el directorio padre si falta. Un archivo corrupto o ausente se trata como estado vacío (arranque normal + reconciliación REST).
- No se commitean tokens ni archivos `flet_client*.json`; en el dispositivo viven únicamente en almacenamiento escribible.

## 5. Red, TLS y cleartext

- `API_BASE_URL` (taller) o la URL configurada en el onboarding (APK) debe apuntar a una dirección **alcanzable desde el dispositivo**:
  - URL HTTPS pública/túnel/reverse proxy con certificado confiable (por ejemplo `https://mi-tunel.example.com`), o
  - IP de la LAN del host que ejecuta la API solo en pruebas de desarrollo con HTTP (por ejemplo `http://192.168.1.20:8000`).
- **Nunca** uses `127.0.0.1` en el APK: en el dispositivo apunta al propio dispositivo, no a la PC.
- `--base-url` de `flet build` es para el **hosting web** de la app (assets/URL base del servidor web de Flet), **no** es la URL de la API. La URL de la API se configura en el onboarding/Ajustes del APK o con `API_BASE_URL` en el taller.
- **TLS estándar:** el cliente HTTP (`httpx`) valida certificados con el almacén del sistema/`certifi`. Está prohibido desactivar la verificación (`verify=False`, `ssl._create_unverified_context`, `CERT_NONE`, `check_hostname = False`) en `gateway/**`, `flet_app/**` y el resto del código cliente; un guard estático falla si aparece.
- **Certificados self-signed / CA propia:** un certificado self-signed **no valida por defecto** y el cliente no lo acepta en silencio. Opciones soportadas:
  - publicar la API detrás de un reverse proxy o túnel con certificado confiable (Let's Encrypt) — recomendado;
  - instalar la CA en el almacén confiable del dispositivo/sistema operativo;
  - en el taller de escritorio, usar `truststore` (opcional, no es dependencia obligatoria) o configurar la CA del sistema.
  - No se incluye un flujo automatizado de CA custom en el APK (follow-up). Ver [`api/tls-reverse-proxy.md`](./api/tls-reverse-proxy.md).
- **Cleartext (solo dev, nunca producción):** Android bloquea HTTP en claro por defecto. El onboarding del APK solo acepta URLs `https://` (rechaza `http://` y loopback). Solo para pruebas explícitas de desarrollo/LAN se puede habilitar manualmente con:

  ```toml
  [tool.flet.android.manifest_application]
  usesCleartextTraffic = "true"
  ```

  `pyproject.toml` mantiene la clave **comentada** como ejemplo; descomentar solo en un build dev-only local y nunca en producción/release. En producción se usa TLS (reverse proxy/túnel; ver [`api/tls-reverse-proxy.md`](./api/tls-reverse-proxy.md)).
- **Permisos mínimos:** `INTERNET` es permiso default de Flet en el manifest Android; los defaults de plataforma/plugins (`ACCESS_NETWORK_STATE`, androidx) no son peligrosos. No se declara `[tool.flet.android.permission]` ni permisos peligrosos (micrófono/`RECORD_AUDIO`, cámara, ubicación, almacenamiento externo). Voz/adjuntos quedan para un seguimiento futuro.

## 6. Onboarding, emparejamiento y Ajustes

- `POST /v1/pairing/code` es **solo loopback/admin** del host del servidor. En el APK Python corre en el dispositivo y no puede alcanzar ese loopback; el dispositivo **no** llama a `/v1/pairing/code` en ningún flujo (guard de tests lo verifica).
- En el APK el emparejamiento se hace in-app:
  1. **Onboarding (primer arranque):** la app pide la URL de la API (solo `https://`, sin loopback ni credenciales en la URL) y el código de emparejamiento entregado por el operador; canjea el código con `POST /v1/pairing/exchange` y persiste `{token, client_id}` en `FLET_APP_STORAGE_DATA/flet_client.json` y la URL en `flet_client_config.json`.
  2. **Token preseed:** si `flet_client.json` ya existe, la app reutiliza el token sin re-emparejar; si falta la URL, el onboarding solo pide la URL.
  3. **Ajustes:** pantalla real para ver la URL actual, editar la URL, re-emparejar por exchange (nuevo código), ver el `client_id` enmascarado y desconectar (limpia token/config y vuelve al onboarding). Un `401` revocado lleva a re-emparejar.
  4. **QR:** el emparejamiento por QR queda como seguimiento futuro.
- **Taller dev:** conserva `.env`/loopback y puede usar `POST /v1/pairing/code` solo en contexto de desarrollo (`FLET_APP_RUNTIME=workshop`/`run_workshop.bat`). El taller es dev-only y nunca se distribuye como producto; el producto es el APK.
- **Telegram (fallback):** no usa pairing de dispositivo; sus tokens de chat se provisionan por loopback/admin (`launcher.bat`/`run_bot.bat` como fallback sin VPS).
- `prepare_client` carga primero el token desde el almacén; si existe, no intenta pairing interactivo. No se debe llamar a `PairingClient.request_code()` desde el APK remoto (el endpoint loopback-only no es alcanzable).

## 7. Ciclo de vida, reconexión y reintento idempotente

- **Ciclo de vida / background:** Flet 1.0.3 expone `page.on_app_lifecycle_state_change`. `PAUSE`/`HIDE`/`DETACH`/`INACTIVE` flushean el cursor durable y pausan el stream SSE (sin red/batería innecesaria); `RESUME`/`SHOW`/`RESTART` reanudan la conexión SSE desde `Last-Event-ID` y encolan una reconciliación/refresh.
- **Cambio de red/error de stream:** el pump reconecta con `Last-Event-ID` (replay durable si el ID sigue retenido, o `resync` `expired`/`unknown` → reconciliación REST/`turn.text`). El turno en vuelo se observa vía `turn.text`/estado.
- **Arranque en frío:** `flet_app/main.py` carga el cursor persistido (`last_event_id`) desde `LocalClientStateStore` y crea el pump con `initial_last_event_id`. Si existe, reconecta con replay o `resync` según retención; si no existe, arranca en vivo (`None`) y reconcilia estado/historial por REST sin duplicar turnos.
- **Reintento idempotente:** `client_msg_id_for_send()` reutiliza el `client_msg_id` del envío lógico pendiente (mismo texto/sesión) tras un fallo de transporte/red; al aceptar el envío se limpia el pendiente. Un texto distinto genera un id nuevo. Reintentar con el mismo `client_msg_id` devuelve el mismo `turn_id`/estado y no crea un segundo turno (reserva atómica persistente en `API_STATE_DB`).
- **Fallback:** si en una versión futura de Flet no existiera el hook de lifecycle, la reconexión por error/cierre del stream con backoff y el arranque en frío con cursor persistido siguen cubriendo resume/caída de red.

## 8. Seguridad y release

### 8.1 Permisos, `allowBackup=false` y manifest

- Permisos esperados en el manifest: `INTERNET` (default de Flet) + defaults de plataforma/plugins como `ACCESS_NETWORK_STATE` y androidx; sin permisos peligrosos (micrófono/`RECORD_AUDIO`, cámara, ubicación, almacenamiento).
- `pyproject.toml` fija `allowBackup = "false"` (string) en `[tool.flet.android.manifest_application]` y mantiene `usesCleartextTraffic` ausente/comentado.
- Tras un build manual, verifica el manifest resultante (no asumas que la plantilla respetó la clave):

  ```powershell
  # Con Android build-tools en el PATH:
  aapt2 dump xmltree build\apk\<apk> --file AndroidManifest.xml
  # Alternativa:
  apkanalyzer manifest print <apk>
  ```

  Debes ver `android:allowBackup="false"`, ausencia de `usesCleartextTraffic`, package `com.sddorchestrator.app`, `versionCode`/`versionName` esperados (`1`/`0.1.0` desde `[tool.flet]`/`project.version`, o los sobrescritos por CLI) y solo los permisos mínimos (`INTERNET` + `ACCESS_NETWORK_STATE` + androidx); sin `RECORD_AUDIO`/cámara/ubicación/almacenamiento.
- **Fallback si la plantilla Flet 1.0.3 ignora `allowBackup`:** usa una plantilla local de Flutter mediante `--template <directorio-o-URL>` (o `--template-dir <ruta-relativa>` apuntando a la plantilla) con el `AndroidManifest.xml` de la plantilla parcheado a `android:allowBackup="false"`, y reconstruye. Verifica de nuevo con `aapt2`/`apkanalyzer`.

### 8.2 Firma debug vs release

- La firma **debug** sirve solo para desarrollo local; no se usa para distribuir.
- Para **release**, usa un keystore y contraseñas que viven **fuera del repositorio** (nunca se commitean; `.gitignore` cubre `*.jks`, `*.keystore`, `*.p12`), pasados por CLI o entorno:
  - `--android-signing-key-store`, `--android-signing-key-store-password`, `--android-signing-key-alias`, `--android-signing-key-password` (familia `--android-signing-key-*`), o
  - variables de entorno equivalentes `FLET_ANDROID_SIGNING_*` (por ejemplo `FLET_ANDROID_SIGNING_KEY_STORE`, `FLET_ANDROID_SIGNING_KEY_STORE_PASSWORD`, `FLET_ANDROID_SIGNING_KEY_ALIAS`, `FLET_ANDROID_SIGNING_KEY_PASSWORD`).
- Verifica la firma del APK (debug solo para desarrollo, con clave debug; release con la clave del keystore externo):

  ```powershell
  apksigner verify --verbose <apk>
  ```

- No hay keystores, tokens ni contraseñas en el repo ni en `docs/`; los guards estáticos fallan si aparecen.

### 8.3 Inspección del paquete (`app.zip`) y del código

- El APK lleva el código Python en `assets/app.zip` (empaquetado por `serious_python package`); `sitepackages.zip` conserva dependencias del servidor por deuda diferida (split cliente-only/staging fuera de alcance). **Esperado:** `sitepackages.zip` incluye las dependencias de `[project].dependencies` (bloat aceptado por C/E diferido), es el componente dominante del tamaño del APK; anota su tamaño en cada release (por ejemplo con `Get-Item` sobre el `sitepackages.zip` de `build/`) y vigila crecimientos anómalos; nunca debe contener `data/`, `.env*`, tokens ni `flet_client*.json`.
- Revisa `app.zip` y confirma que **no** contiene:
  - `.env*`, `data/`, `sessions.json*`, `bot.log*`, `flet_client*.json`, tokens/secretos;
  - `tests/`, `docs/`, `examples/`, `scripts/`, `requirements.txt`, `uv.lock`, `*.egg-info`, `tmp/`, `pyproject.toml`, launchers `.bat`;
  - `api/`, `frontends/`, `handlers/`, `opencode/`, `persistence/`, `bot.py`, `api_main.py`;
  - `sessions.example.json`, `scripts/get_chat_id.py` (excluido vía `scripts/`), `telegram_config.py` y los archivos de gobernanza raíz `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`, `NOTICE` (excluidos por higiene de paquete).
- Confirma que **sí** están las raíces del cliente: `main.pyc` (o `main.py`), `flet_app/`, `gateway/`, `contracts/`, `services/`, `core_config.pyc` (o `core_config.py`), `utils/`, `locales/`, `formatting/` y `LICENSE`.
- Guard estático: el código cliente no contiene `verify=False`/`ssl._create_unverified_context`/`CERT_NONE`; el repo trackeado no tiene keystores ni secretos.

## 9. Checklist manual de precondiciones y verificación

- [ ] `docs/flet-apk.md` existe y describe build, TLS/cleartext, `INTERNET`/permisos mínimos, `allowBackup=false`, almacenamiento, onboarding/Ajustes, firma y lifecycle.
- [ ] `pyproject.toml` no habilita `usesCleartextTraffic` por defecto (solo ejemplo comentado) y declara `allowBackup = "false"`.
- [ ] No hay keystores (`*.jks`, `*.keystore`, `*.p12`) ni tokens/secretos commiteados en el repo.
- [ ] `pyproject.toml` no declara `[tool.flet.android.permission]` ni permisos peligrosos (`RECORD_AUDIO`, cámara, ubicación, almacenamiento).
- [ ] El código cliente usa TLS estándar (sin `verify=False`); un certificado self-signed es rechazado por defecto.
- [ ] La URL de la API en el APK usa HTTPS con certificado confiable (o CA instalada/`truststore` donde aplique); nunca `127.0.0.1`; `http://` solo en build dev-only con cleartext explícito y nunca en producción.
- [ ] El onboarding del APK pide URL HTTPS + código y canjea únicamente `POST /v1/pairing/exchange` (nunca `/v1/pairing/code`); Ajustes permite editar URL/re-emparejar/desconectar; el preseed reutiliza token sin re-pairing.
- [ ] `FLET_APP_STORAGE_DATA` se usa para token/estado/cursor/config; el bundle de la app permanece solo lectura.
- [ ] Higiene de build: compilar desde un worktree o `git archive` limpio, sin residuos ignorados con sufijos dinámicos (`sessions.json.bak-<ts>`, `bot.log.archive-*` u otros) porque la lista `exclude` exacta no cubre esos sufijos; verificar `assets/app.zip` antes de distribuir.
- [ ] Build manual ejecutado con `.venv\Scripts\flet.exe build apk --split-per-abi --python-version 3.13` (o `build aab --python-version 3.13`) usando `.venv` con `flet==1.0.3` (no el `flet` global), Flutter 3.44.8, JDK 17 y Android SDK; release firmado con keystore/`FLET_ANDROID_SIGNING_*` fuera del repo; `apksigner verify --verbose <apk>` pasa (debug con clave debug; release con clave externa).
- [ ] Manifest verificado con `aapt2 dump xmltree build\apk\<apk> --file AndroidManifest.xml` o `apkanalyzer manifest print <apk>`: `android:allowBackup="false"`, sin `usesCleartextTraffic`, package `com.sddorchestrator.app`, `versionCode` 1 y `versionName` 0.1.0 (o los sobrescritos por CLI), permisos solo `INTERNET` + `ACCESS_NETWORK_STATE` + androidx; si la plantilla ignoró `allowBackup`, se aplicó el fallback `--template`/`--template-dir` y se re-verificó.
- [ ] `assets/app.zip` inspeccionado: sin `.env*`/`data/`/`sessions.json*`/`bot.log*`/`tests/`/`docs/`/`examples/`/`scripts/`/`requirements.txt`/`uv.lock`/`*.egg-info`/`pyproject.toml`/launchers/`sessions.example.json`/`scripts/get_chat_id.py`/`telegram_config.py`/`SECURITY.md`/`CONTRIBUTING.md`/`CODE_OF_CONDUCT.md`/`CHANGELOG.md`/`NOTICE`/servidor (`api/`, `frontends/`, `handlers/`, `opencode/`, `persistence/`, `bot.py`, `api_main.py`); presentes `main.pyc`, `flet_app/`, `gateway/`, `contracts/`, `services/`, `core_config.pyc`, `utils/`, `locales/`, `formatting/`, `LICENSE`; `sitepackages.zip` esperado (deps del proyecto, incluidas las del servidor por C/E diferido) con tamaño anotado y sin datos/secretos.
- [ ] `flet build apk` no forma parte de CI; la verificación automática es estática/documental.
- [ ] El taller dev-only se lanza con `run_workshop.bat` (`FLET_APP_RUNTIME=workshop`) y no se presenta como producto; el fallback Telegram sigue disponible con `launcher.bat`/`run_bot.bat`.
- [ ] Prueba manual en dispositivo (onboarding/red/Ajustes): onboarding URL HTTPS + código canjea solo `POST /v1/pairing/exchange` (nunca `/v1/pairing/code`); preseed de token solo pide URL; Ajustes permite editar URL, re-emparejar por exchange y desconectar; un `401` revocado lleva a re-emparejar; `http://` se rechaza y un certificado self-signed no valida por defecto (TLS estándar).
- [ ] Prueba manual en dispositivo (UI/streaming): streaming con throttle `FLET_STREAM_MAX_FPS` (~20 fps) y `turn.text` final renderizado como Markdown; load-more del historial (pager 30/tope 150); tabla Markdown ancha dentro del ancho del chat (celdas con wrap, sin `Row` con scroll horizontal ni desbordamiento); diálogo de permisos scrolleable; touch targets ≥48dp, insets/notch y teclado sin recortar composer/diálogos.
- [ ] Prueba manual en dispositivo (lifecycle/almacenamiento): background→foreground reconecta con `Last-Event-ID` (replay durable o resync); reintento con el mismo `client_msg_id` no duplica turno; logs, token, estado y cursor se escriben bajo `FLET_APP_STORAGE_DATA`/`FLET_APP_STORAGE_CACHE`/`FLET_APP_STORAGE_TEMP` (nunca en el bundle read-only) y la app no falla al importar con el bundle solo lectura.

### Evidencia de build de paridad (HEAD `8c8e9b8`, 2026-12-28)

- **Comando:** `.venv\Scripts\flet.exe build apk --yes --split-per-abi --python-version 3.13 --arch arm64-v8a --no-rich-output`, ejecutado desde un `git archive` limpio de `8c8e9b8` en `%TEMP%\opencode\apk-staging-8c8e9b8` (sin residuos ignorados con sufijos dinámicos; log de build fuera del staging). Entorno: Flutter 3.44.8, JDK 17.0.13, Android SDK/build-tools 36.1.0. **Resultado:** `EXIT 0` en el primer intento, sin cambios de código ni reintentos.
- **Artefacto (no versionado):** `%TEMP%\opencode\apk-staging-8c8e9b8\build\apk\sdd-orchestrator-arm64-v8a.apk`, 62,405,090 bytes, SHA256 `393a2515ae70688632e421b8c4a428faa0169aea451bb4987920d3cbdd821a69`, SHA1 `f05604bff1c050bfed0e7a0e399cf2cae6002153`.
- **Manifest (`aapt2`):** package `com.sddorchestrator.app`, label `SDD Orchestrator`, `versionName 0.1.0`, `versionCode 2001` (split ABI), minSdk 24, targetSdk 36, `arm64-v8a`; `android:allowBackup=false`; sin `usesCleartextTraffic`, `networkSecurityConfig` ni `debuggable`; permisos `INTERNET`, `ACCESS_NETWORK_STATE`, `DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` (sin peligrosos). **Firma:** debug, esquema v2, certificado `CN=Android Debug` (release con keystore externo queda como gate manual).
- **`assets/app.zip`:** 1,369,212 bytes, **119 entradas** (118 `.pyc` + `LICENSE`); raíces presentes `main.pyc`, `core_config.pyc`, `flet_app/` (48), `gateway/` (11), `contracts/` (2), `services/` (48), `utils/` (3), `locales/` (2), `formatting/` (2), `LICENSE`; 0 coincidencias de excluidos sensibles/servidor/gobernanza (`api/`, `frontends/`, `handlers/`, `opencode/`, `persistence/`, `bot.py`, `api_main.py`, `.env*`, `data/`, `sessions.json*`, `bot.log*`, `flet_client*`, `tests/`, `docs/`, `scripts/`, `scripts/get_chat_id.py`, `tmp/`, `pyproject.toml`, `uv.lock`, `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`, `NOTICE`, launchers, egg-info).
- **Dependencias (`sitepackages.zip`):** 24,327,996 bytes (~23.2 MiB), 3,699 entradas; incluye deps de servidor (`openai`, `telegram`, `fastapi`, `uvicorn`, `starlette`) por C/E diferido (R-DEP-04), sin `data/`/`.env`/tokens; `stdlib.zip` 10,119,036 bytes; `extract.zip` vacío (0 entradas).
- **Pendiente manual (no cubierto por este build):** smoke en dispositivo físico (R-UI-01: onboarding exchange-only, insets/teclado/notch, lifecycle, TLS self-signed, streaming/load-more/tablas con wrap) y firma release con keystore externo.
