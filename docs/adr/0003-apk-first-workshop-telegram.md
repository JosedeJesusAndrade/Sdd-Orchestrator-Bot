# ADR 0003 — Producto APK-first, taller de desarrollo y fallback Telegram

- **Estado:** Aceptado
- **Fecha:** 2026-12-20
- **Contexto del cambio:** `sdd/apk-build-readiness` (diseño #843/#844, tareas #845)
- **Ámbito:** jerarquía de clientes, entry de empaquetado, taxonomía de paquetes y tooling de taller
- **Relacionado:** [ADR 0001 — Core frontend-agnóstico](0001-frontend-agnostic-core.md)

## Contexto

El producto nació como bot de Telegram y creció con una API HTTP/SSE `/v1` y una
UI Flet. La documentación y el copy seguían describiendo a Telegram como dueño
del producto y a la UI de escritorio como cliente principal, con un APK tratado
como trabajo futuro. El build real de Android impone además una restricción de
layout: Flet 1.0.3 valida el entry como `<stem>.py` en la raíz de
`package_app_path` (no acepta un `--module-name` en subcarpeta) y empaqueta las
rutas de primer nivel del repositorio.

La decisión es tanto de producto como técnica:

1. **APK Android** (`flet_app` + entry raíz `main.py` + `[tool.flet]`) es la
   interfaz **principal y única real** que se distribuye.
2. La UI Flet de escritorio/web es el **taller de desarrollo** (dev-only),
   comparte el mismo código `flet_app` sin fork y sirve para iterar contra el
   contrato exacto del APK.
3. **Telegram** (`frontends/telegram/`, `bot.py`) es el **fallback** para operar
   sin VPS ni dispositivo Android, sobre el mismo `/v1`.

## Decisión

### Jerarquía y layout (Opción 1)

- Se mantiene el layout actual (sin reestructurar ni mover paquetes) y se añade
  un shim delgado `main.py` en la raíz que delega en `flet_app.main` y ejecuta
  `ft.run(main)`.
- `package_app_path` es la raíz del repositorio; `[tool.flet]` y
  `[tool.flet.android]` definen identidad, dependencias, `split_per_abi`, override
  de `jni` y `allowBackup`, y `[tool.flet.app].exclude` lista rutas relativas
  exactas (sin globs) para dejar fuera servidor, datos, tests, docs y secretos.
- `main.py` se contempla en `py-modules`; `contracts/` es el leaf de DTOs que
  re-exportan `api/schemas.py` y `gateway/dto.py` (decoupling de P2). El build
  real con `flet build apk`/`aab` es manual (checklist en `docs/flet-apk.md`) y
  **no** corre en CI.

### Alternativas rechazadas

- **`tool.flet.app.path = "flet_app"` (sección `[tool.flet.app]`):** empaquetaría
  solo `flet_app/` y rompería los imports de `gateway/`, `contracts/`,
  `services/`, `core_config.py`, `utils/` y `locales/`.
- **Mover paquetes a `clients/` o renombrar `flet_app/`:** churn masivo de imports,
  tests y fronteras por un beneficio cosmético; se difiere como follow-up.
- **`--module-name` apuntando a una subcarpeta:** Flet 1.0.3 solo acepta un
  archivo hermano del `package_app_path`, no un paquete anidado.
- **Directorio de staging de build con allowlist:** resolvería el paquete mínimo
  de raíz, pero añade complejidad de build; queda como follow-up (C/E).

### Taxonomía de clientes

| Paquete / entry | Rol | Notas |
|---|---|---|
| `flet_app/` + `main.py` + `[tool.flet]` | APK Android (principal) y taller Flet (dev-only) | Mismo código compartido, sin fork; `FLET_APP_RUNTIME` distingue `apk` de `workshop`. |
| `frontends/telegram/` + `bot.py` | Fallback Telegram | Cliente HTTP/SSE con token por chat `telegram:{chat_id}`. |
| `contracts/` | Leaf de DTOs compartidos | Fuente única re-exportada por `api/schemas.py` y `gateway/dto.py`. |
| `clients/` | **No se crea ahora** | Follow-up de reestructuración; el layout actual + shim raíz cubre el build. |

### Tooling y copy

- El taller dev-only usa `run_workshop.bat` (`FLET_APP_RUNTIME=workshop`) o el
  `flet run` manual; conserva `.env`/loopback y es explícitamente dev-only.
- `launcher.bat`/`run_bot.bat` quedan como launchers del fallback Telegram.
- Las etiquetas visibles y docstrings describen la UI como compartida
  APK + taller (`FletChatView.source_label = "📱 App"`), sin referirse a ella
  como producto de escritorio.

### No-objetivos diferidos (D14)

- **(C)** split de dependencias cliente-only y **(E)** staging build dir con
  allowlist/`pyproject.toml` mínimo: el `sitepackages.zip` del APK conserva
  dependencias del servidor; bloat aceptado en este change y registrado en
  R-DEP-04.
- Reestructuración a `clients/` o mover/renombrar paquetes (`flet_app/`,
  `gateway/`, `services/`, `core_config.py`).
- Emparejamiento por QR; token en Keystore nativo; automatización de CA
  custom/self-signed (solo guía y limitación documentadas).
- `RECORD_AUDIO`/voz/micrófono/adjuntos; OAuth/SSO; F8 (workdir multi-tenant);
  Loki/Sentry.
- Build real de APK en CI (solo guards estáticos y checklist manual); assets
  propios/icono-splash (aplican los default de Flet); `extract_packages`
  (verificar en dispositivo si algún paquete falla por `__file__`).

## Consecuencias

**Positivas**

- El APK es construible desde el repo sin mover paquetes ni romper imports,
  tests o fronteras existentes.
- Un solo `flet_app` compartido evita divergencia entre el APK y el taller; el
  taller valida el mismo contrato `/v1` antes de empaquetar.
- El fallback Telegram sigue disponible sin VPS y sin cambios de contrato.
- La documentación, los launchers y el copy reflejan el producto real.

**Costos / riesgos**

- `exclude` es manual y no cubre artefactos con sufijos dinámicos (backups de
  sesiones/logs); se mitiga con guards estáticos y el checklist de `app.zip`.
- `allowBackup=false` depende de que la plantilla Flet 1.0.3 respete
  `manifest_application`; se verifica en el manifest y hay fallback documentado
  con plantilla local (`--template`/`--template-dir`).
- `flet run` directo con variables de storage sin `FLET_APP_RUNTIME=workshop`
  cae en modo APK (fail-closed); el launcher de taller evita la fricción.

## Referencias

- `docs/flet-apk.md` — build, almacenamiento, TLS, onboarding/Ajustes, firma y
  checklist manual del APK.
- ADR 0001 — core frontend-agnóstico (sigue vigente).
- `docs/api/target-architecture.md`, `docs/api/contract.md`,
  `docs/api/pairing.md`, `docs/api/tls-reverse-proxy.md`.
