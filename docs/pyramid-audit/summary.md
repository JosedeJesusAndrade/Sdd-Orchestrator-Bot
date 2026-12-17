# Auditoría de clasificación por comportamiento — test-pyramid-hardening (Phase 0 + Phase 1a)

Fecha: 2026-12-16
Alcance: 100% de los **1895** tests recolectados en el HEAD `81fd13f` (inventario auditado).
Inventario completo actualizado: `docs/pyramid-audit/classification_inventory.tsv` (1895 filas + encabezado; gitignored por `/docs/`).
Resumen por archivo: `docs/pyramid-audit/classification_by_file.txt` (generado en Phase 0).
Mapa rastreado para CI: `tests/pyramid_classification.py` (defaults por archivo + overrides por test + `SNAPSHOT_COUNTS`).

## Método

Clasificación **por comportamiento, no por path**, combinando análisis AST de los 184 archivos de test y revisión manual de los grupos ambiguos:

1. Extracción AST por test: colaboradores instanciados (resolución transitiva de helpers locales y fixtures), I/O real vs fake, mecanismo (`subprocess`/`run_python`/`probe_import`, `TestClient`/`build_client`, `httpx.AsyncClient`, uvicorn loopback, SQLite, archivos `tmp_path`), y objetivo de aserción.
2. Reglas normativas del design (Amendment 2):
   - `unit`: un solo unit bajo prueba; colaboradores hand-faked; sin I/O real.
   - `component`: UI/widget/screen/controller/handler/presenter/view con fakes; `TestClient` in-process con fakes; también tests cuyo único I/O es `tmp_path`/FS de entrada/salida o fixtures sin seam real de store/DB/API/red (política (a) y re-auditoría).
   - `integration`: ≥2 colaboradores reales cruzando un seam: app FastAPI real + `TokenStore`/SQLite real, `HttpGateway` real + API, `SessionStore`/`SessionService` reales con `tmp_path`, servicios reales + backend fake, loopback/uvicorn real, SQLite real, persistencia real de `sessions.json`/capacidad.
   - `architecture`: intérprete Python fresco (`subprocess`/`run_python`/`probe_import`).
   - `static`: AST/fuente/import-scan sin proceso ni runtime.
   - `e2e`: proceso/stack/red/motor real (0 en default).
3. `TestClient` + fakes (p. ej. `test_app`, `test_deps`, `test_errors` handlers) se dejó como `component` legítimo (Amendment 2), no como `integration`. Los `tests/api/**` con `create_app` real + `TokenStore` real (`build_client` o `TokenStore(tmp_path)`) se clasificaron `integration`.

## Política (a) — liberación de 68 tests `tmp_path`/FS-only (Phase 1a)

Se liberaron de `integration` a `component` los 68 tests cuyo único I/O es `tmp_path`/filesystem sin seam real de store/DB/API/red (por superficie):

| Archivo | Tests liberados | Superficie |
|---|---:|---|
| `tests/test_explorer_screen.py` | 17 | screen + `WorkdirService` real sobre FS |
| `tests/test_characterization_wdir.py` | 14 | handler `/wdir` + `WorkdirService` real sobre FS |
| `tests/test_flet_data_controllers.py` | 9 | controllers Flet + `WorkdirService` real sobre FS |
| `tests/test_characterization_pr.py` | 8 | handler/PR service con archivo `CHANGELOG.md` en `tmp_path` |
| `tests/test_workdir_paths.py` | 7 | `PathGuard` sobre FS temporal |
| `tests/test_characterization_voice.py` | 6 | lectura de audio real en `tmp_path` |
| `tests/test_health_service.py` | 4 | lectura de `pyproject.toml` en `tmp_path` |
| `tests/test_characterization_config.py` | 3 | `SettingsService`/`WorkdirService` reales sobre FS |
| **Total** | **68** | |

## Re-auditoría de borderline (Phase 1a, 27 tests adicionales)

Sobre los 414 `integration` restantes tras la política (a), se re-inspeccionaron casos borderline con colaboradores fake o solo `tmp_path` inerte, sin store/DB/API/red reales. Se liberaron **27** más a `component`; los casos claros de integración no se tocaron:

| Archivo / test | Tests | Evidencia / razón |
|---|---:|---|
| `tests/test_engine_capacity.py` (parser/lectura de JSON en `tmp_path`, excepto `test_write_then_load_round_trips` y los 2 de composition) | 25 | `load_engine_capacity(path)` sobre archivo fixture; sin store/DB/API/red; `test_missing_verdict_is_none` usa ruta inerte. Se conservan `integration`: `test_write_then_load_round_trips` (escritura+lectura real) y los 2 de `build_prompt_stack` |
| `tests/test_opencode_db.py::test_open_sessions_direct_falls_back_to_the_cli` | 1 | `query_opencode_db` monkeypatcheado fake + `db_path` inexistente inerte; no se ejercita SQLite real |
| `tests/integration/test_flet_http.py::test_events_parses_frames_and_sends_last_event_id` | 1 | `httpx.MockTransport` fake + parser SSE de `HttpGateway`; sin API/store/red reales |
| **Total re-auditoría** | **27** | |

Ejemplos que **NO** se tocaron (integración clara): `tests/api/**` con `create_app` real + `TokenStore` real (178+), `tests/test_session_store.py` (`SessionStore` real), `tests/test_workdir_service.py` (`SessionStore`/`WorkdirService` reales), `tests/test_composition.py` (stack real), `tests/gateway/test_parity.py` (`HttpGateway` real + API), uvicorn loopback (`test_loop_integration`, `test_single_loop_covives`), `tests/test_opencode_sessions.py`/`test_opencode_db.py` (SQLite real), `tests/test_persistence.py`/`test_session_backup.py` (persistencia real), `tests/test_flet_lifecycle.py` (`LocalTokenStore` real en archivo).

## Conteos post-auditoría (inventario 1895 tests)

| Tier | Conteo | % de B | % de T | Estado de banda |
|---|---:|---:|---:|---|
| `unit` | 884 | 50.8% | 46.6% | PASS (50–65% de B, guía) |
| `component` | 468 | 26.9% | 24.7% | WARN guía (>25% de B; no bloqueante) |
| `integration` | 387 | 22.3% | 20.4% | PASS (15–25% de B, guía) |
| `architecture` | 64 | — | 3.4% | G/T = 8.23% |
| `static` | 92 | — | 4.9% | G/T = 8.23% |
| `e2e` | 0 | — | 0.0% | PASS (≤2% de T) |

Denominadores exactos:
- `B = unit + component + integration = 1739`
- `G = architecture + static = 156`
- `E = e2e = 0`
- `T = B + G + E = 1895`

## Chequeo de bandas (sin manipular marcadores)

| Métrica | Fórmula | Valor | Regla | Resultado |
|---|---|---|---|---|
| `unit` | unit / B | 884/1739 = **50.83%** | 50–65% (guía) | PASS |
| `component` | component / B | 468/1739 = **26.91%** | 15–25% (guía) | WARN (guía, no bloqueante) |
| `integration` | integration / B | 387/1739 = **22.25%** | 15–25% (guía) | PASS |
| Gate duro | (unit+component) / B | 1352/1739 = **77.75%** | ≥75% | **PASS** |
| Guardrails | G / T | 156/1895 = **8.23%** | ≤5% verde; 5–8% warning; >8% bloqueante | **FAIL bloqueante (KNOWN_GAP pre-dedupe, tarea 3.8)** |
| E2E | E / T | 0/1895 = **0.00%** | ≤2% target; >2% bloqueante | PASS |

### Calibración del guard incluyendo sus propios tests (Phase 1b)

El guard `tests/test_pyramid_metrics.py` añade 3 tests `static` (módulo `pytestmark = pytest.mark.static`), que se cuentan a sí mismos en la colección (1898 tests):

| Tier | Conteo | % de B | % de T |
|---|---:|---:|---:|
| `unit` | 884 | 50.83% | 46.58% |
| `component` | 468 | 26.91% | 24.66% |
| `integration` | 387 | 22.25% | 20.39% |
| `architecture` | 64 | — | 3.37% |
| `static` | 95 | — | 5.01% |
| `e2e` | 0 | — | 0.00% |

`B=1739`, `G=159`, `E=0`, `T=1898`; gate `1352/1739 = 77.75%` PASS; `G/T = 159/1898 = 8.38%` (KNOWN_GAP pre-dedupe, tarea 3.8; documentado en el guard, no oculto en métricas: `--check` sale 1 por esta regla); `E/T = 0%` PASS. El guard está verde porque trata únicamente `G/T >8%` como warning/KNOWN_GAP explícito con techo 8.5% y falla duro ante cualquier otro gate o invariante estructural.

### Hallazgos

1. **Gate duro y bandas conductuales:** tras política (a) + re-auditoría, `unit+component = 77.75%` cumple el gate ≥75%; `integration = 22.25%` dentro de guía. `component = 26.91%` queda por encima de la guía 15–25% (solo warning, no bloqueante).
2. **Guardrails G/T >8% (KNOWN_GAP pre-dedupe):** 156 guardrails (64 `architecture` + 92 `static`) = 8.23% del total (8.38% incluyendo los 3 tests del guard). Requiere dedupe/fusión de sondas (tarea 3.8) para bajar a ≤8% (≤~151) y target ≤5% (≤~95). Las conversiones `architecture→static` (tarea 3.7) no reducen G. No se manipularon marcadores.
3. **Presupuesto de runtime (gap de Phase 1b):** el full actual tarda ~126s con 25 fases top ≥1.01s (incluye sondas subprocess `architecture`, uvicorn `integration` y sleeps de `opencode_server_backend`); el re-level/batch y determinismo quedan en tareas 3.3–3.8, 7.1–7.2 y 3.5.

## Misclasificaciones vs heurística por path

Heurística por path (default inicial): `tests/e2e/**`→e2e, `tests/integration/**`→integration, `tests/api/**`→component, resto→unit. Sin marcadores explícitos previos (0 `pytestmark`).

Heurística path: unit 1478 (78.0%), component 405 (21.4%), integration 12 (0.6%), architecture 0, static 0, e2e 0.
**1090 / 1895 (57.5%)** tests difieren de la heurística por path tras política (a) + re-auditoría.

Matriz heurística → comportamiento (actualizada):

| Heurística \ Comportamiento | unit | component | integration | architecture | static | Total |
|---|---:|---:|---:|---:|---:|---:|
| unit | 744 | 411 | 201 | 58 | 64 | 1478 |
| component | 140 | 53 | 178 | 6 | 28 | 405 |
| integration | 0 | 4 | 8 | 0 | 0 | 12 |

### Grupos clave mal clasificados por la heurística

- **`tests/api/**` con app FastAPI real + `TokenStore`/SQLite real (`build_client`/`TokenStore(tmp_path)`) → `integration`** (no `component`): 178 tests api pasan de component a integration; ejemplos: `tests/api/test_auth.py` (13), `tests/api/test_health.py` (7), `tests/api/test_boundary_validation.py` (23), `tests/api/test_route_contracts.py` (19), `tests/api/test_routes_conversations.py` (12), `tests/api/test_routes_prompts.py` (14), `tests/api/test_tokens.py` (9), `tests/api/test_response_models.py` (8), `tests/api/test_workdir_peers.py` (4).
- **Tests de servicio con `SessionStore`/SQLite/archivo real → `integration`** (no `unit`): `tests/test_session_store.py` (20), `tests/test_workdir_service.py` (62), `tests/test_session_service.py` (9), `tests/test_settings_service.py` (7), `tests/services/test_persistence_origin.py` (7), `tests/test_session_store_migration.py` (6), `tests/test_opencode_db.py` (6), `tests/test_opencode_sessions.py` (13), `tests/test_composition.py` (24), `tests/test_engine_capacity.py` (3), `tests/test_persistence.py` (3), `tests/test_session_backup.py` (1), etc.
- **Sondas con intérprete fresco (`subprocess`/`run_python`/`probe_import`) → `architecture`** (nunca unit/component/integration): 64 tests. Principales: `tests/test_config_server_guard.py` (10), `tests/test_flet_data_boundary.py::test_data_modules_import_headless` (9), `tests/test_config_split.py` (8), `tests/test_import_no_side_effects.py` (7), `tests/test_config_failfast.py` (5), `tests/test_log_format_selection.py` (4), `tests/test_seam_support.py` (4), `tests/test_import_headless.py` (2), `tests/test_bot_lazy_api.py` (2), `tests/test_core_isolation_boundary.py` (2), `tests/api/test_import_headless.py` (2), `tests/api/test_api_boundary.py` (1), `tests/api/test_api_main.py` (1), `tests/api/test_config.py::test_import_with_invalid_env_never_exits` (1), `tests/api/test_process_guard.py::test_second_process_is_rejected` (1), `tests/test_frontend_gate.py::test_frontend_gate_module_is_ptb_free` (1), `tests/test_agent_sessions.py::test_agent_sessions_module_is_ptb_free` (1), `tests/test_composition.py::test_composition_module_is_ptb_free` (1), `tests/test_opencode_sessions.py::test_opencode_sessions_module_is_ptb_free` (1), `tests/test_session_buckets.py::test_helper_module_is_flet_free` (1), `tests/test_ui_strings.py::test_strings_module_is_flet_free` (1), `tests/test_workdir_service.py::test_workdir_service_is_ptb_free` (1).
- **Checks AST/fuente/import-scan → `static`** (no `unit`/`component`): 92 tests. Principales: `tests/api/test_router_service_map.py` (26), `tests/test_flet_gateway_sources_drift.py` (9), `tests/test_frontend_boundary.py` (7), `tests/test_flet_workdir_wiring.py` (6), `tests/test_flet_uses_submit.py` (4), `tests/test_flet_data_boundary.py` (4 static), `tests/test_env_example.py` (4), `tests/test_import_scan.py` (4), `tests/test_closeout.py` (3), `tests/test_component_tokens.py` (3), `tests/test_flet_disconnect_ast.py` (3), `tests/test_flet_disconnect_wiring.py` (3), `tests/gateway/test_adapter_boundary.py` (3), `tests/gateway/test_ocp.py` (2), `tests/test_core_strings.py` (2), `tests/test_documentation_copy.py` (2), y singulares de frontera/AST (`test_bot_lazy_api` 1, `core_isolation_boundary` 1, `api_boundary` 1, `api/test_single_loop_covives` 1, `test_explorer_screen` 1, `test_handlers_boundary` 1, `test_workdir_service::test_env_tokens_only_in_effective_workdir` 1).
- **`TestClient` in-process con colaboradores fake → `component`** (se mantiene legítimamente): `tests/api/test_app.py` (8), `tests/api/test_deps.py` (7), `tests/api/test_errors.py` (4 handlers), `tests/api/test_chat_view.py` (11), `tests/api/test_permission_presenter.py` (7); no se forzó `integration`.
- **View/handler/controller con fakes → `component`** (no `unit`): ej., `tests/test_chat_shell.py` (15), `tests/test_composer_state.py` (17), `tests/test_drawer.py` (20), `tests/test_characterization_session_info.py` (15), `tests/test_characterization_session_routing.py` (18), `tests/test_characterization_config.py` (22), `tests/test_telegram_permission_presenter.py` (19), `tests/test_message_bubble.py` (16), `tests/test_flet_permission_presenter.py` (21).

## Los 6 archivos `tests/test_characterization_*.py` (100 tests)

| Archivo | Tests | unit | component | integration | Nota |
|---|---:|---:|---:|---:|---|
| `test_characterization_config.py` | 22 | 0 | 22 | 0 | 19 handler/fakes + 3 FS-only liberados a component (política a) |
| `test_characterization_pr.py` | 19 | 11 | 8 | 0 | 8 tests FS-only liberados a component (política a) |
| `test_characterization_session_info.py` | 15 | 0 | 15 | 0 | handler + fakes |
| `test_characterization_session_routing.py` | 18 | 0 | 18 | 0 | router + fakes |
| `test_characterization_voice.py` | 12 | 1 | 11 | 0 | 5 handler/fakes + 6 audio real en tmp_path liberados a component (política a) |
| `test_characterization_wdir.py` | 14 | 0 | 14 | 0 | 14 tests FS-only liberados a component (política a) |
| **Total** | **100** | **12** | **88** | **0** | |

## Inventario

- Formato TSV con columnas exactas: `test_nodeid | path_autoclass_actual | collaborators | io | mechanism | assertion_target | behavior_category | misclassified | reason` (separador TAB).
- Cobertura: **1895/1895** filas (== colección auditada).
- `misclassified` recalculado contra heurística por path: 1090 Y / 805 N.
- Spot-checks verificados:
  - `tests/test_session_store.py::test_create_session` → `integration` (SessionStore real + archivo JSON).
  - `tests/test_workdir_service.py::test_list_discovers_git_dir_and_git_file` → `integration` (SessionStore real + WorkdirService + FS).
  - `tests/api/test_health.py::test_health_is_open` → `integration` (create_app + TokenStore real en `tmp_path`).
  - `tests/api/test_app.py::test_create_app_builds_with_core` → `component` (create_app + fake_core sin store real ejercitado).
  - `tests/test_seam_support.py::test_probe_reports_core_config_as_frontend_free` → `architecture` (`probe_import`).
  - `tests/api/test_router_service_map.py::test_router_only_uses_its_service_allowlist` → `static` (AST/fuente).
  - `tests/test_engine_capacity.py::test_missing_verdict_is_none` → `component` (ruta inerte en tmp_path).
  - `tests/test_opencode_db.py::test_open_sessions_direct_falls_back_to_the_cli` → `component` (fake query + missing path).
  - `tests/integration/test_flet_http.py::test_events_parses_frames_and_sends_last_event_id` → `component` (MockTransport fake).

## Recomendaciones / pendientes

1. **Dedupe de guardrails (tarea 3.8):** bajar G/T de 8.38% a ≤8% (sin bloquear; objetivo ≤5%) fusionando sondas duplicadas; mantener `architecture` para intérprete fresco y `static` para AST sin proceso. `tests/test_pyramid_metrics.py` documenta el KNOWN_GAP y fallará si G/T supera el techo 8.5% o si cualquier otro gate falla.
2. **Re-level/batch de sondas subprocess (tareas 3.3–3.5):** las 35 sondas lentas se convertirán a `static` o se batchearán como `architecture`; objetivo fast ≤90s (actual 23.9s), full ≤270s (actual 126s), <10 tests >1s (actual top-25 ≥1.01s, ~24–25 >1s). El guard static tarda ~1.5s por escaneo AST completo; candidato a optimización o `slow` si el presupuesto estricto lo exige.
3. **Phase 5 (e2e):** E=0 actual; al añadir tests opt-in `e2e`, actualizar `SNAPSHOT_COUNTS`/inventario y re-evaluar G/T.
4. **Política de cobertura:** sin umbral en PR; nightly report-only (task 2.2/7.3).
5. **Checkpoint obligatorio tras Phase 4:** re-evaluar bandas con datos reales de `real_service_stack` (nuevos tests `integration`) y actualizar snapshot/mapa.

## Dedupe de guardrails y teardown de integración (tareas 3.8 y 3.9, 2026-12-16)

### Tarea 3.8 — Dedupe/merge de guardrails

Inventario 1:1 completo: `docs/pyramid-audit/dedupe-inventory.md` (99 nodos
antiguos → 20 nodos nuevos + 5 comportamientos cubiertos por nodos existentes;
todas las aserciones preservadas, sin manipular marcadores).

- Duplicados exactos eliminados (4): scan estático de `services/` en
  `api/test_api_boundary.py` (cubierto por `test_core_isolation_boundary.py`),
  scan de `gateway/http.py` en `test_frontend_boundary.py` (cubierto por
  `gateway/test_adapter_boundary.py`), `test_composition_module_is_ptb_free` y
  `test_workdir_service_is_ptb_free` (ambos cubiertos por
  `test_core_isolation_boundary.py::test_core_modules_are_ptb_free`).
- Fusión de casos similares/parametrizados preservando todas las aserciones:
  `test_router_service_map` (26→2), `test_flet_gateway_sources_drift` (9→1),
  `test_flet_data_boundary` headless (9→1), `test_config_server_guard` (5→1 y
  4→1), `test_api_import_headless` (2→1), `test_config_failfast` (5→2; el caso
  de carga válida queda cubierto por `test_config_split::test_load_telegram_config_returns_typed_config`),
  y consolidación de guards estáticos sobre el mismo fuente/AST:
  `test_flet_disconnect_wiring` (3→1), `test_flet_disconnect_ast` (3→1),
  `test_flet_uses_submit` (4→1), `test_flet_workdir_wiring` (6→2),
  `test_closeout` (3→1), `test_component_tokens` (3→1),
  `gateway/test_adapter_boundary` (3→1), `gateway/test_ocp` (2→1),
  `test_env_example` (4→1), `test_import_scan` (4→1).

Conteos G before → after (incluye los 3 tests static del guard y los 2 tests
nuevos de 3.9):

| Métrica | Antes | Después | Diff |
|---|---:|---:|---:|
| `unit` | 884 | 884 | 0 |
| `component` | 468 | 468 | 0 |
| `integration` | 387 | 389 | +2 (3.9) |
| `architecture` | 64 | 43 | -21 |
| `static` | 95 | 37 | -58 |
| `e2e` | 0 | 0 | 0 |
| `B` | 1739 | 1741 | +2 |
| `G` | 159 | 80 | -79 |
| `T` | 1898 | 1821 | -77 |
| `G/T` | 8.38% (bloqueante KNOWN_GAP) | **4.39% PASS (≤5%)** | -3.99 pp |

Gate duro `(unit+component)/B`: `1352/1741 = 77.66%` PASS; `component`
`468/1741 = 26.88%` WARN guía (no bloqueante); `unit` 50.78% PASS;
`integration` 22.34% PASS; `E/T` 0% PASS. `scripts/test_metrics.py --check`
sale **0**. Se eliminó el KNOWN_GAP/techo 8.5% de `pyramid_metrics_core.py` y
`test_pyramid_metrics.py`; las bandas estándar (5–8% warning, >8% bloqueante)
se conservan. `SNAPSHOT_COUNTS` actualizado en `tests/pyramid_classification.py`
y overrides de nodos borrados eliminados.

### Tarea 3.9 — Teardown/hermeticidad de integración

- `api/main.py`: `install_api_on_loop` envuelve `server.serve()` con
  `_serve_with_graceful_cancel`, que al recibir `CancelledError` ejecuta el
  `shutdown()` real de uvicorn (cierre de sockets/lifespan) antes de re-lanzar
  la cancelación. Antes, cancelar la task dejaba el puerto escuchando.
- `tests/api/server_helpers.py`: `_teardown_api_task` cancela/espera la task con
  timeout acotado (`API_TEARDOWN_TIMEOUT_SECONDS=5.0`), consume excepciones y
  falla si la task no termina; `assert_port_is_closed` verifica conexión
  rechazada y bind posible; `running_api` mantiene el `finally` que siempre
  ejecuta el teardown.
- `tests/integration/test_server_teardown.py` (2 tests integration): verifican
  cierre/rebind del puerto, ausencia de task `api_server` pendiente, cero hijos
  de `multiprocessing` y cero hilos nuevos tras el teardown, tanto en salida
  normal como cuando el cuerpo del test lanza excepción.
- Suite integration local corrida dos veces seguidas: **388 passed, 1 skipped,
  1432 deselected** en 55.50s / 58.84s de test time (wall 57.52s / 61.15s),
  exit 0; sin puertos ocupados entre corridas. Presupuesto ≤120s OK.
- Nota de hermetismo: el servidor loopback corre como task en el mismo loop (no
  hay hilo de servidor ni proceso hijo que unir); la verificación de "0
  procesos huérfanos" a nivel SO del suite completo no es viable in-process sin
  una dependencia de inspección de procesos (p. ej. psutil); se cubre con
  verificación de task/puerto/hilo/multiprocessing y doble corrida consecutiva.

### Fixes menores

- `.github/workflows/nightly.yml`: mensaje de skip explícito
  `tests/e2e absent, skipping E2E (explicit skip, not a pass)`.
- `pytest-cov==6.0.0` permanece únicamente en el extra `nightly` de
  `pyproject.toml`; `dev` solo contiene `ruff`, `mypy`, `pytest`,
  `pytest-asyncio` (no hay referencias a `pytest-cov` en `dependencies` ni en
  `dev`/`gui`).

## Phase 1c — Integración con servicios reales + checkpoint Phase 4 (2026-12-16)

### CI — cache de pip

- `.github/workflows/ci.yml` (jobs `fast`, `integration`, `architecture`, `test`
  matriz) y `.github/workflows/nightly.yml` (jobs `e2e`, `coverage`):
  `actions/setup-python@v5` ahora usa `cache: 'pip'` +
  `cache-dependency-path: pyproject.toml`; se eliminó el paso
  `python -m pip install --upgrade pip` (el pip bundled de setup-python es
  suficiente para `pip install -e ".[dev,gui]"`).
- Objetivo: recortar el costo de install/setup (~17s) para acercar el job
  `architecture` a <30s (pytest local/CI ~10s; presupuesto formal ≤60s). No se
  puede medir GitHub Actions localmente; configuración YAML preservada, jobs
  sin cambios de lógica.

### Tarea 4.0 — Cancelación mid-stream (precondición P1)

- `api/main.py`: `_close_active_connections(server)` cierra los transports de
  `server.server_state.connections` en `_serve_with_graceful_cancel` antes de
  `server.shutdown()`. Sin esto, el `shutdown()` de uvicorn espera a que termine
  cada conexión abierta y una respuesta SSE en vuelo bloquea el apagado
  indefinidamente.
- `tests/integration/test_server_teardown.py`: tercer test
  `test_cancelling_server_mid_stream_closes_port_and_leaves_no_task` abre un SSE
  real (`GET /v1/events` autenticado), confirma `event: hello`, cancela la task
  `api_server` con cota de 5s y verifica cierre/rebind del puerto, 0 tasks
  `api_server` pendientes, 0 hijos de multiprocessing, 0 excepciones no
  manejadas en el loop y 0 logs ERROR durante el teardown. Sin sleeps fijos.

### Tareas 4.1 / 4.2 — `real_service_stack` y flujos

- `tests/integration/real_service_stack.py`: fixture `real_service_stack`
  (async, scope función) construye servicios REALES sobre `tmp_path`:
  `SessionStore(tmp_path/"sessions.json")`, `SessionService` (catálogo stub,
  fetch/stats/cache stub), `EffectiveWorkdir`, `WorkdirService(root=tmp_path/"work",
  home=tmp_path)`, `SettingsService`, `PromptService`, `_ScriptedBackend`
  (fake `AIBackend` con `supports_live_progress=True`, `execute` devuelve
  `AIBackendResult(stdout=..., session_id="ses_scripted1")`, `cancel`),
  `create_app`, `TokenStore` con token emitido, y `HttpGateway` sobre un
  transporte ASGI in-process con streaming real (reemplazo de
  `httpx.ASGITransport`, que bufferiza el body y no soporta SSE infinito).
  Expone `store`, servicios, `app`, `http`, `gateway`, `token`, `cid`,
  `backend`, `session_path`, `work_root`, `initial_workdir`, `target_workdir`.
  `tests/integration/conftest.py` registra la fixture. Hermético: solo
  `tmp_path`, sin `.env`, sin motor/red/bot/Flet.
- `tests/integration/test_real_services_flow.py` (4 tests, `integration`):
  1. `prompt submit → SSE terminal`: `gateway.submit` + stream SSE hasta
     `turn.completed`; `turn.text` contiene el stdout del backend; sesión
     persiste `real_id` y `prompt_count=1`; `session_details` coincide.
  2. `session switch`: crear `alpha`/`beta`, `switch_session("alpha")`,
     `list_sessions`/`session_details` y `SessionStore` fresco confirman el
     puntero activo persistido.
  3. `settings/workdir`: `set_setting("timeout", 120)`, `select_workdir`,
     `get_settings`, `workdir` summary (current/workdir/recent) y relectura con
     un `SessionStore` nuevo confirman persistencia.
  4. `SSE replay`: captura el `event_id` terminal, reconecta con
     `last_event_id=terminal.event_id-1` y verifica que el terminal se
     reproduce con mismo `type`/`event_id`/`turn_id`.
- Sin sleeps fijos: lecturas de stream con `asyncio.wait_for(..., timeout=5.0)`
  y heartbeat SSE configurado a 0.01s en la fixture.

### Checkpoint obligatorio Phase 4 — antes → después

| Métrica | Antes | Después | Diff |
|---|---:|---:|---:|
| `unit` | 884 | 884 | 0 |
| `component` | 468 | 468 | 0 |
| `integration` | 389 | 394 | +5 (4.0 +1, 4.2 +4) |
| `architecture` | 44 | 44 | 0 |
| `static` | 37 | 37 | 0 |
| `e2e` | 0 | 0 | 0 |
| `B` | 1741 | 1746 | +5 |
| `G` | 81 | 81 | 0 |
| `T` | 1822 | 1827 | +5 |
| `integration / B` | 22.34% | **22.57%** | +0.23 pp |
| Buffer a 25% de B | 46 tests / 2.66 pp | **42 tests / 2.43 pp** | -4 |
| Gate `(unit+component)/B` | 77.66% PASS | **77.43% PASS** | -0.23 pp |
| `G/T` | 4.45% PASS | **4.43% PASS** | -0.02 pp |
| `T` | 1822 | 1827 | +5 |

- `integration` sigue dentro de guía (≤25% de B); gate duro ≥75% PASS;
  guardrails G/T ≤5% PASS; e2e 0% PASS. `component` = 26.80% WARN de guía (no
  bloqueante, igual que antes). No se necesitó decisión ni ajuste de marcadores.
- Phase 4 agregó 5 tests `integration` en total (1 de 4.0 + 4 de 4.2), dentro
  del rango esperado 4–8.

### Verificación local (2026-12-16, `.venv\Scripts\python.exe`, Python 3.13.2)

- Nuevos tests: `test_server_teardown.py` + `test_real_services_flow.py` → **7
  passed in 9.34s**.
- `pytest tests/ -m integration -q --durations=15` → **393 passed, 1 skipped,
  1433 deselected in 58.14s** (≤120s OK).
- `pytest tests/ -m "architecture or static" -q` → **81 passed, 1746 deselected,
  1 warning in 43.23s**.
- `pytest tests/ --collect-only -q --strict-markers` → **1827 tests collected in
  7.74s**.
- Guard `pytest tests/test_pyramid_metrics.py -q` → **3 passed, 1 warning in
  3.27s** (warning guía component 26.80%).
- `python scripts/test_metrics.py --check` → **exit 0**: unit 884 50.63% PASS;
  component 468 26.80% WARN; integration 394 22.57% PASS; gate 1352/1746 77.43%
  PASS; guardrails 81/1827 4.43% PASS; e2e 0%.
- `ruff check .` → `All checks passed!`; `mypy . --strict` → `Success: no issues
  found in 365 source files`.
- Full `pytest -q` → **1825 passed, 2 skipped, 1 warning in 92.78s**.
- Hermeticidad: `.env` renombrado temporalmente y restaurado; nuevos tests
  (`test_real_services_flow.py` + `test_server_teardown.py`) → **7 passed in
  8.89s**; `ENV_EXISTS=True BAK_LEFT=False`.
- Sin commits/push; sin bot/Flet/engine.

## Phase 2 — Dedupe de characterization (tarea 6.1, 2026-12-16)

Inventario 1:1 completo: `docs/pyramid-audit/characterization-dedupe-inventory.md`
(100 filas old nodeid → decisión → covering behavior test → tier → justificación).
Dedupe conservador: se eliminaron solo 4 tests `component` de
`tests/test_characterization_session_routing.py` cuya aserción/comportamiento
exacto ya estaba cubierto por tests de comportamiento ejecutables; los 96
supervivientes conservan su tier del mapa vigente y sus aserciones originales.

- Eliminados (4, todos `component` → covering behavior `unit`):
  - `test_characterization_session_routing.py::test_delete_keeps_the_opencode_history`
    → `tests/test_session_service.py::test_delete_keeps_opencode_history_and_returns_the_outcome`
    (mismo `DeleteOutcome`/store/no-subprocess; el covering test además verifica
    `store.sessions == []` e invalidación de caché).
  - `test_characterization_session_routing.py::test_subcommand_is_case_insensitive[LIST|List|lIsT]`
    (3 nodos) → `tests/test_session_commands.py::test_parser_is_case_insensitive[LIST|List|lIsT]`
    (mismos parámetros; dispatch `list` cubierto por
    `test_dispatch_list_returns_the_snapshot` y por el handler conservado
    `test_list_dispatches_to_list_with_discovered`).
- Kept: 96 (22 config, 19 pr, 15 session_info, 14 session_routing, 12 voice,
  14 wdir), con justificación por test en el inventario (render/copia única de
  handler, edge cases, wiring handler→store, logs únicos, etc.). No se
  debilitó ninguna aserción ni se modificó ningún otro archivo de test.
- Tiers de los 6 archivos (mapa vigente): antes 12 unit + 88 component + 0
  integration; después **12 unit + 84 component + 0 integration** (los
  supervivientes conservan su tier). Nota: el desglose histórico
  `57 component / 31 integration / 12 unit` corresponde al audit previo a la
  política (a), que liberó los 31 `integration` FS-only a `component`.
- `tests/pyramid_classification.py`: `SNAPSHOT_COUNTS` component `468 → 464`;
  sin overrides nuevos para nodos eliminados (no existían); el default de
  `test_characterization_session_routing.py` sigue `component`.

### Conteos before → after (tarea 6.1)

| Métrica | Antes (Phase 1d) | Después (6.1) | Diff |
|---|---:|---:|---:|
| `unit` | 884 | 884 | 0 |
| `component` | 468 | 464 | -4 |
| `integration` | 394 | 394 | 0 |
| `architecture` | 44 | 44 | 0 |
| `static` | 37 | 37 | 0 |
| `e2e` | 4 | 4 | 0 |
| `B` | 1746 | 1742 | -4 |
| `G` | 81 | 81 | 0 |
| `E` | 4 | 4 | 0 |
| `T` | 1831 | 1827 | -4 |
| `unit / B` | 884/1746 = 50.63% | **884/1742 = 50.75% PASS** | +0.12 pp |
| `component / B` | 468/1746 = 26.80% WARN | **464/1742 = 26.64% WARN** | -0.16 pp |
| `integration / B` | 394/1746 = 22.57% | **394/1742 = 22.62% PASS** | +0.05 pp |
| Gate `(unit+component)/B` | 1352/1746 = 77.43% PASS | **1348/1742 = 77.38% PASS** | -0.05 pp |
| `G/T` | 81/1831 = 4.42% PASS | **81/1827 = 4.43% PASS** | +0.01 pp |
| `E/T` | 4/1831 = 0.22% PASS | **4/1827 = 0.22% PASS** | 0.00 pp |

- Bandas/gates: `unit` 50.75% PASS; `component` 26.64% WARN guía (no
  bloqueante); `integration` 22.62% PASS; gate duro 77.38% PASS (≥75%);
  guardrails 4.43% PASS (≤5%); e2e 0.22% PASS (≤2%). Sin manipular marcadores.
- `python scripts/test_metrics.py --check`: **exit 0**.

### Verificación local (2026-12-16, `.venv\Scripts\python.exe`, Python 3.13.2)

- `pytest tests/ --collect-only -q --strict-markers`: **1827 tests collected in
  11.95s**; 1 categoría por test (guard verde).
- Selecciones: fast `-m "not slow and not integration and not architecture and
  not e2e"` **1381/1827 (446 deselected)**; `-m integration` **394/1827**;
  `-m architecture` **44/1827**; `-m e2e` **4/1827**.
- Guard `pytest tests/test_pyramid_metrics.py -q`: **3 passed, 1 warning in
  4.01s** (warning guía component 464/1742 = 26.64%).
- `python scripts/test_metrics.py --check`: **exit 0**: unit 50.75% PASS;
  component 26.64% WARN; integration 22.62% PASS; gate 1348/1742 = 77.38% PASS;
  guardrails 81/1827 = 4.43% PASS; e2e 4/1827 = 0.22% PASS.
- 6 archivos characterization: **96 passed in 7.17s**.
- Cobertura preservada (nodos covering ejecutables): `test_session_service.py::test_delete_keeps_opencode_history_and_returns_the_outcome`,
  `test_session_commands.py::test_parser_is_case_insensitive` (3 params),
  `test_session_commands.py::test_dispatch_list_returns_the_snapshot`,
  `test_characterization_session_routing.py::test_list_dispatches_to_list_with_discovered`
  → **6 passed in 7.33s**.
- Full `pytest -q`: **1821 passed, 6 skipped, 1 warning in 142.55s** (2 skipped
  preexistentes + 4 e2e skipped por defecto; 1 warning guía component).
- Hermeticidad (sin `.env`): `.env` renombrado temporalmente y restaurado;
  6 characterization + `test_session_service.py` + `test_session_commands.py`
  → **187 passed in 3.96s**; `HERMETIC_EXIT=0 ENV_EXISTS_AFTER=True
  BAK_LEFT=False`.
- `ruff check .` → `All checks passed!`; `mypy . --strict` → `Success: no issues
  found in 369 source files`.
- Sin commits/push; sin bot/Flet/engine; sin cambios de código de producto.
- Nota de tracking: `docs/` está en `.gitignore` (`/docs/`), así que
  `docs/pyramid-audit/characterization-dedupe-inventory.md` y `summary.md`
  requieren force-add por el orquestador.
