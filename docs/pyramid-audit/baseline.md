# Baseline — test-pyramid-hardening (Phase 0, tarea 0.1)

Fecha: 2026-12-16
Entorno: Windows 11, `.venv\Scripts\python.exe` = Python 3.13.2, pytest 9.1.1.
HEAD: `81fd13f` (sin cambios en el árbol de trabajo).

## Comandos y salidas

### Colección

```
.venv\Scripts\python.exe -m pytest tests/ --collect-only -q
```

Salida: `1895 tests collected in 7.13s` (segunda ejecución de referencia: `7.39s`).

### Suite completa con duraciones (ejecución 1)

```
.venv\Scripts\python.exe -m pytest tests/ -q --durations=25
```

Salida: `1893 passed, 2 skipped in 148.04s (0:02:28)` (wall medido: `151s`).

- Total recolectado: **1895**
- Pasaron: **1893**
- Skipped: **2**
- Tiempo total (pytest): **148.04s** (wall 151s)
- Top-25 `--durations=25`: los 25 más lentos quedaron en `>= 1.10s`; por lo tanto hay **al menos 25 tests >1s** (el top-25 está saturado).
- Tests >1s en top-25 (ejecución 1): 25.

### Suite completa con duraciones (ejecución 2, `--durations=0`)

```
.venv\Scripts\python.exe -m pytest tests/ -q --durations=0
```

Salida: `1893 passed, 2 skipped in 151.83s (0:02:31)` (wall medido: `154.39s`).

- Tests con fase `call` >1s: **24**
- Variabilidad observada en la frontera ~1.0–1.2s entre corridas (por eso la ejecución 1 mostró 25 en top-25 y la 2 mostró 24 en `--durations=0`). Lista de los >1s de la ejecución 2:

| Duración | Test |
|---:|---|
| 7.90s | `tests/test_config_split.py::test_flet_main_imports_without_telegram_vars` |
| 6.42s | `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` |
| 3.95s | `tests/test_import_no_side_effects.py::test_import_server_lifecycle_does_not_touch_bot_log` |
| 2.78s | `tests/api/test_import_headless.py::test_import_api_without_flet_available` |
| 2.53s | `tests/api/test_import_headless.py::test_import_api_in_this_environment_does_not_load_flet` |
| 2.53s | `tests/api/test_api_main.py::test_importing_api_main_does_not_load_telegram_or_flet` |
| 2.50s | `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data.gateway_sources]` |
| 2.49s | `tests/test_config_split.py::test_core_modules_do_not_load_telegram` |
| 2.47s | `tests/api/test_api_boundary.py::test_importing_composition_loads_no_transport_modules` |
| 2.43s | `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data.event_pump]` |
| 2.12s | `tests/api/test_loop_integration.py::test_installed_task_serves_a_request` |
| 2.06s | `tests/test_bot_lazy_api.py::test_import_bot_reports_api_disabled_by_default` |
| 1.90s | `tests/api/test_single_loop_covives.py::test_uvicorn_covives_with_a_telegram_like_task` |
| 1.87s | `tests/test_bot_lazy_api.py::test_import_bot_with_api_off_skips_http_stack` |
| 1.74s | `tests/test_import_no_side_effects.py::test_import_opencode_server_package_does_not_touch_bot_log` |
| 1.73s | `tests/test_core_isolation_boundary.py::test_frontends_telegram_loads_telegram` |
| 1.45s | `tests/test_seam_support.py::test_probe_detects_telegram_when_it_is_imported` |
| 1.22s | `tests/test_opencode_server_backend.py::test_timeout_is_reset_by_every_event` |
| 1.22s | `tests/test_config_split.py::test_services_composition_does_not_load_telegram` |
| 1.19s | `tests/test_config_split.py::test_import_services_composition_without_allow_list` |
| 1.14s | `tests/test_composition.py::test_composition_module_is_ptb_free` |
| 1.12s | `tests/test_opencode_server_backend.py::test_backend_permission_budget_expiry_is_reported_as_expired` |
| 1.01s | `tests/test_opencode_server_backend.py::test_idle_timeout_without_terminal_event_raises_and_aborts` |
| 1.01s | `tests/test_opencode_server_backend.py::test_abort_uses_the_workdir` |

### Estado actual de marcadores

- `pyproject.toml` `[tool.pytest.ini_options]`: solo `asyncio_mode = "auto"`, `testpaths = ["tests"]`, `addopts = ["-v", "--tb=short", "--strict-markers"]`.
- **No hay sección `markers`.**
- **0 usos** de `pytestmark` o `pytest.mark.{unit,component,integration,architecture,static,e2e,slow}` en `tests/**/*.py`.
- No hay `tests/e2e/`; `tests/integration/` existe con 2 archivos (12 tests).

### Distribución heurística actual (solo referencia, NO es la auditoría)

- `tests/root` (tests/*.py): 1327 tests
- `tests/api`: 405 tests
- `tests/services`: 73 tests
- `tests/gateway`: 70 tests
- `tests/integration`: 12 tests
- Total: 1895

### Skipped (2)

Ambos son condicionales de plataforma POSIX omitidos en Windows:

- `tests/test_workdir_paths.py::test_is_forbidden_for_a_posix_system_dir` (`skipif os.name == "nt"`)
- `tests/test_workdir_service.py::test_delete_posix_system_dir_forbidden` (`skipif os.name == "nt"`)

## Evidencia cruda

- `baseline_collect.txt` — salida de `--collect-only -q`.
- `baseline_durations.txt` — salida de la ejecución 1 (`--durations=25`).
- `baseline_durations_all.txt` — salida de la ejecución 2 (`--durations=0`).
- `nodeids.txt` — lista de 1895 nodeids recolectados.

## Resumen de presupuesto inicial

- Total actual: **1895** tests, **148.04s** (primera corrida).
- Tests >1s: **24** (ejecución 2; `>=25` en ejecución 1).
- Objetivos futuros: fast ≤90s (stretch 60s), integration ≤120s, architecture ≤60s, full secuencial ≤270s, <10 tests >1s, CI wall-clock ≤3min.
- Los tests más lentos son sondas de import/config con subproceso (frontera de arquitectura) y 2 tests de uvicorn/sleep; consistente con el diseño.

## Actualización Phase 1a/1b — estado post-auditoría (2026-12-16)

- Inventario `classification_inventory.tsv` actualizado: política (a) liberó 68 tests `tmp_path`/FS-only de `integration` a `component`; la re-auditoría borderline liberó 27 adicionales (25 de `test_engine_capacity.py`, `test_opencode_db.py::test_open_sessions_direct_falls_back_to_the_cli`, `test_flet_http.py::test_events_parses_frames_and_sends_last_event_id`).
- Conteos post-auditoría sobre los 1895 tests auditados: `unit=884`, `component=468`, `integration=387`, `architecture=64`, `static=92`, `e2e=0`.
  - `B=1739`, `G=156`, `E=0`, `T=1895`.
  - `unit` 50.83% de B (PASS), `component` 26.91% de B (WARN guía, no bloqueante), `integration` 22.25% de B (PASS); gate `unit+component = 1352/1739 = 77.75%` PASS; `G/T = 156/1895 = 8.23%` FAIL bloqueante (KNOWN_GAP pre-dedupe tarea 3.8); `E/T = 0%` PASS.
- Con el guard `tests/test_pyramid_metrics.py` (3 tests `static`) la colección pasa a 1898: `unit=884`, `component=468`, `integration=387`, `architecture=64`, `static=95`, `e2e=0`; `B=1739`, `G=159`, `E=0`, `T=1898`; gate 77.75% PASS; `G/T=159/1898=8.38%` KNOWN_GAP documentado en el guard (techo 8.5%, referencia a tarea 3.8); `E/T=0%`.
- Mapa rastreado de clasificación: `tests/pyramid_classification.py` (`FILE_DEFAULT`, `OVERRIDES`, `SNAPSHOT_COUNTS`) generado desde el inventario; fuente de verdad para CI, no el TSV gitignored.
- Verificación Phase 1 (medida): fast subset `1446 passed, 1 skipped, 451 deselected in 23.86s`; full `1896 passed, 2 skipped in 125.98s`; top-25 `--durations` con 25 fases ≥1.01s (sondas `architecture`, uvicorn `integration`, sleeps `opencode_server_backend` y el guard static ~1.48s); `scripts/test_metrics.py --check` sale 1 únicamente por `G/T >8%` (KNOWN_GAP pre-dedupe). Detalle en `docs/pyramid-audit/post_audit_full.txt` (gitignored).
