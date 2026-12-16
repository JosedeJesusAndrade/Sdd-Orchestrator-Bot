# Inventario de tests lentos (>1s) y disposición (tarea 3.5)

Cambio: `test-pyramid-hardening` · Fecha: 2026-12-16 · Modo: `engram`

Fuente principal: `docs/pyramid-audit/post_audit_durations_all.txt` (`pytest --durations=0`,
1898 tests recolectados, corrida post-auditoría previa a la tarea 3.8). Inventario
**completo** de los **26 tests con duración >1s** (no es muestra representativa).
Tiers tomados del inventario de auditoría `docs/pyramid-audit/classification_inventory.tsv`
y del mapa rastreado `tests/pyramid_classification.py`; el guard
`tests/test_pyramid_metrics.py` es `static` (por `pytestmark` del módulo, añadido después
de la auditoría). El estado actual se verificó contra la colección vigente tras 3.8/3.9
(**1821 tests recolectados**).

## Resumen

- Total inventariado: **26/26** tests >1s.
- Estado actual tras 3.8: **20 siguen existiendo**; **6 fueron removidos/fusionados por
  dedupe** (4 fusionados en 2 nodos nuevos con loop; 2 duplicados exactos eliminados
  cubiertos por un nodo preexistente).
- Breakdown por tier al momento de la medición:
  - `architecture`: 16 (10 vigentes + 6 removidos/fusionados).
  - `integration`: 5 (5 vigentes).
  - `unit`: 4 (4 vigentes).
  - `static`: 1 (1 vigente).
- Disposición por tarea:
  - **dedupe 3.8**: 6 filas removidas/fusionadas.
  - **batch 3.3**: 16 filas `architecture` (10 vigentes + 4 fusionadas en 2 nodos nuevos
    + 2 duplicados exactos cubiertos por `test_core_modules_are_ptb_free`).
  - **batch 3.4**: 0 filas >1s (los probes env-config de `test_config_failfast`,
    `test_config_server_guard`, `test_import_no_side_effects`, `test_log_format_selection`,
    `api/test_config` están <1s en esta corrida y entran igualmente en 3.4).
  - **3.7**: 0 conversiones a `static` de estas filas; todas las sondas `architecture`
    requieren intérprete fresco y se mantienen `architecture` batcheadas.
  - **3.5**: 10 filas — 5 `integration` (mantener `integration` + `slow`), 4 `unit`
    (`slow` temporal + 7.2), 1 `static` (optimizar o `slow`).
  - **determinismo 7.2**: 4 filas (`unit` de `test_opencode_server_backend`).
  - **7.1**: 0 filas de esta lista.

## Reemplazos por dedupe (3.8) para filas removidas/fusionadas

| Old nodeid(s) | New nodeid / cobertura | Tier | Detalle |
|---|---|---|---|
| `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data.event_pump]` (6.43s) y `[flet_app.data.gateway_sources]` (2.97s) | `tests/test_flet_data_boundary.py::test_data_modules_import_headless` | architecture | Parametrizados (9 casos) fusionados en loop sobre `_DATA_MODULES`; mismas sondas `probe_import` y aserciones |
| `tests/api/test_import_headless.py::test_import_api_without_flet_available` (1.87s) y `test_import_api_in_this_environment_does_not_load_flet` (1.83s) | `tests/api/test_import_headless.py::test_import_api_is_headless_and_flet_free` | architecture | Ambos probes fusionados en un test con todas las aserciones |
| `tests/test_workdir_service.py::test_workdir_service_is_ptb_free` (1.50s) y `tests/test_composition.py::test_composition_module_is_ptb_free` (1.23s) | `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` | architecture | Duplicados exactos eliminados; nodo preexistente (fila #3) cubre `services.workdir_service` y `services.composition` con `loaded == set()` (más estricto que solo `telegram`) |

## Inventario completo (26 filas)

| # | Nodeid (corrida `--durations=0`) | Duración | Tier | Disposición | Tareas | Estado actual tras 3.8 |
|---:|---|---:|---|---|---|---|
| 1 | `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data.event_pump]` | 6.43s | architecture | dedupe/merge en loop + batch `probe_import_batch`; mantener architecture (intérprete fresco) | 3.8, 3.3, 3.7 | **Removido por dedupe** → `tests/test_flet_data_boundary.py::test_data_modules_import_headless` (architecture) |
| 2 | `tests/api/test_api_boundary.py::test_importing_composition_loads_no_transport_modules` | 4.09s | architecture | batch `probe_import_batch`; mantener architecture (intérprete fresco) | 3.3, 3.7 | Sigue existiendo |
| 3 | `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` | 3.45s | architecture | batch `probe_import_batch`; mantener architecture; además es cobertura superviviente de #12 y #16 | 3.3, 3.7 | Sigue existiendo |
| 4 | `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data.gateway_sources]` | 2.97s | architecture | dedupe/merge en loop + batch `probe_import_batch`; mantener architecture | 3.8, 3.3, 3.7 | **Removido por dedupe** → `tests/test_flet_data_boundary.py::test_data_modules_import_headless` (architecture) |
| 5 | `tests/test_config_split.py::test_core_modules_do_not_load_telegram` | 2.59s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` env/import) | 3.3, 3.7 | Sigue existiendo |
| 6 | `tests/api/test_api_main.py::test_importing_api_main_does_not_load_telegram_or_flet` | 2.47s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` fresco) | 3.3, 3.7 | Sigue existiendo |
| 7 | `tests/test_config_split.py::test_flet_main_imports_without_telegram_vars` | 2.29s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` fresco) | 3.3, 3.7 | Sigue existiendo |
| 8 | `tests/api/test_import_headless.py::test_import_api_without_flet_available` | 1.87s | architecture | dedupe/merge de ambos probes + batch; mantener architecture | 3.8, 3.3 | **Removido por dedupe** → `tests/api/test_import_headless.py::test_import_api_is_headless_and_flet_free` (architecture) |
| 9 | `tests/api/test_import_headless.py::test_import_api_in_this_environment_does_not_load_flet` | 1.83s | architecture | dedupe/merge de ambos probes + batch; mantener architecture | 3.8, 3.3 | **Removido por dedupe** → `tests/api/test_import_headless.py::test_import_api_is_headless_and_flet_free` (architecture) |
| 10 | `tests/api/test_loop_integration.py::test_installed_task_serves_a_request` | 1.70s | integration | mantener `integration` + marcar `slow` (uvicorn loopback >1s) | 3.5 | Sigue existiendo |
| 11 | `tests/api/test_single_loop_covives.py::test_uvicorn_covives_with_a_telegram_like_task` | 1.61s | integration | mantener `integration` + marcar `slow` (uvicorn loopback >1s) | 3.5 | Sigue existiendo |
| 12 | `tests/test_workdir_service.py::test_workdir_service_is_ptb_free` | 1.50s | architecture | dedupe: duplicado exacto eliminado | 3.8 | **Removido por dedupe** → `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` (architecture; nodo preexistente, fila #3) |
| 13 | `tests/test_bot_lazy_api.py::test_import_bot_with_api_off_skips_http_stack` | 1.49s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` fresco) | 3.3, 3.7 | Sigue existiendo |
| 14 | `tests/test_bot_lazy_api.py::test_import_bot_reports_api_disabled_by_default` | 1.42s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` fresco) | 3.3, 3.7 | Sigue existiendo |
| 15 | `tests/test_config_split.py::test_services_composition_does_not_load_telegram` | 1.27s | architecture | batch `probe_import_batch`; mantener architecture (probe `run_python` env/import) | 3.3, 3.7 | Sigue existiendo |
| 16 | `tests/test_composition.py::test_composition_module_is_ptb_free` | 1.23s | architecture | dedupe: duplicado exacto eliminado | 3.8 | **Removido por dedupe** → `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` (architecture; nodo preexistente, fila #3) |
| 17 | `tests/test_opencode_server_backend.py::test_timeout_is_reset_by_every_event` | 1.22s | unit | determinismo (esperas por eventos) + `slow` temporal | 7.2, 3.5 | Sigue existiendo |
| 18 | `tests/test_pyramid_metrics.py::test_exactly_one_category_marker_per_collected_test` | 1.17s | static | optimizar guard o marcar `slow` | 3.5 | Sigue existiendo |
| 19 | `tests/test_concurrency_config.py::test_all_concurrency_limit_paths_agree[9]` | 1.16s | integration | mantener `integration` + marcar `slow` (real-stack >1s) | 3.5 | Sigue existiendo |
| 20 | `tests/test_opencode_server_backend.py::test_backend_permission_budget_expiry_is_reported_as_expired` | 1.12s | unit | determinismo (esperas por eventos) + `slow` temporal | 7.2, 3.5 | Sigue existiendo |
| 21 | `tests/test_core_isolation_boundary.py::test_frontends_telegram_loads_telegram` | 1.12s | architecture | batch `probe_import_batch`; mantener architecture (intérprete fresco) | 3.3, 3.7 | Sigue existiendo |
| 22 | `tests/test_concurrency_config.py::test_all_concurrency_limit_paths_agree[x]` | 1.10s | integration | mantener `integration` + marcar `slow` (real-stack >1s) | 3.5 | Sigue existiendo |
| 23 | `tests/test_seam_support.py::test_probe_detects_telegram_when_it_is_imported` | 1.06s | architecture | batch `probe_import_batch` (sondas de seam support) | 3.3, 3.7 | Sigue existiendo |
| 24 | `tests/test_concurrency_config.py::test_all_concurrency_limit_paths_agree[1]` | 1.02s | integration | mantener `integration` + marcar `slow` (real-stack >1s) | 3.5 | Sigue existiendo |
| 25 | `tests/test_opencode_server_backend.py::test_abort_uses_the_workdir` | 1.02s | unit | determinismo (esperas por eventos) + `slow` temporal | 7.2, 3.5 | Sigue existiendo |
| 26 | `tests/test_opencode_server_backend.py::test_idle_timeout_without_terminal_event_raises_and_aborts` | 1.01s | unit | determinismo (esperas por eventos) + `slow` temporal | 7.2, 3.5 | Sigue existiendo |

## Verificación del subset fast (>1s actuales)

El subset fast oficial excluye `slow`, `integration`, `architecture` y `e2e`. En la
colección actual **no existe ningún test con marcador `slow`** (búsqueda de
`pytest.mark.slow`/`pytestmark` con `slow`: 0 coincidencias). Por tanto, los tests
`unit`/`component`/`static` de la lista anterior siguen entrando al subset fast.

Chequeo dirigido con `pytest --durations` (`-m "not slow"`, 2026-12-16) sobre los
candidatos fast de la lista:

| Nodeid | Tier | Duración actual |
|---|---|---:|
| `tests/test_pyramid_metrics.py::test_exactly_one_category_marker_per_collected_test` | static | 1.34s |
| `tests/test_opencode_server_backend.py::test_timeout_is_reset_by_every_event` | unit | 1.22s |
| `tests/test_opencode_server_backend.py::test_backend_permission_budget_expiry_is_reported_as_expired` | unit | 1.12s |
| `tests/test_opencode_server_backend.py::test_idle_timeout_without_terminal_event_raises_and_aborts` | unit | 1.01s |
| `tests/test_opencode_server_backend.py::test_abort_uses_the_workdir` | unit | 1.01s |

- Resultado: **5 tests >1s permanecen en el subset fast** (4 `unit` + 1 `static`; 0 `component`).
- Disposición pendiente en 3.5/7.2: los 4 `unit` de `test_opencode_server_backend` pasan a
  esperas deterministas (7.2) y `slow` temporal si sigue >1s (3.5); el guard `static` se
  optimiza o se marca `slow` (3.5).
- En este batch **no se modificaron marcadores ni código/tests**.

## Notas

- La corrida fuente (`post_audit_durations_all.txt`) se ejecutó antes de 3.8/3.9 y por eso
  lista nodos parametrizados que hoy ya no existen por el dedupe; aquí se conservan las 26
  filas originales con su mapeo explícito a nodo/reemplazo actual.
- El guard `tests/test_pyramid_metrics.py` no aparece en el TSV de auditoría (se añadió
  después); su tier `static` es el marcado por `pytestmark` del módulo y confirmado por
  colección (`-m "static and not unit"`).
- Task 3.4 (probes env-config con `run_script_batch`) sigue vigente para los tests <1s de
  `test_config_failfast`, `test_config_server_guard`, `test_import_no_side_effects`,
  `test_log_format_selection` y `api/test_config`; ninguno figura entre los 26 >1s.
