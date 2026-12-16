# Inventario de dedupe/merge de guardrails (tarea 3.8)

Cambio: `test-pyramid-hardening` · Fecha: 2026-12-16 · Modo: `engram`

Alcance: tests `architecture` y `static` (guardrails). No se tocaron tests de
comportamiento (`unit`, `component`, `integration`) ni sus tiers; los 100 tests
de characterization conservan su tier (el dedupe de characterization es la tarea
6.1). No se eliminó protección única ni se debilitó ninguna aserción.

## Resultado G before → after

| Metrics | Antes (pre-dedupe, incluye 3 tests del guard) | Después (3.8 + 2 tests nuevos de 3.9) | Diff |
|---|---:|---:|---:|
| `unit` | 884 | 884 | 0 |
| `component` | 468 | 468 | 0 |
| `integration` | 387 | 389 | +2 (teardown 3.9) |
| `architecture` | 64 | 43 | -21 |
| `static` | 95 | 37 | -58 |
| `e2e` | 0 | 0 | 0 |
| `B = unit+component+integration` | 1739 | 1741 | +2 |
| `G = architecture+static` | 159 | 80 | -79 |
| `E = e2e` | 0 | 0 | 0 |
| `T = B+G+E` | 1898 | 1821 | -77 |
| `G/T` | 159/1898 = **8.38%** (KNOWN_GAP, bloqueante) | 80/1821 = **4.39%** (PASS, objetivo ≤5%) | -3.99 pp |

- Gate duro `(unit+component)/B`: `1352/1741 = 77.66%` PASS (≥75%).
- `unit` 50.78% de B PASS; `component` 26.88% de B WARN guía (no bloqueante);
  `integration` 22.34% de B PASS.
- `python scripts/test_metrics.py --check`: **exit 0** (sin violaciones bloqueantes).
- Sin manipular marcadores: los tiers de los nodos supervivientes son los que
  ya tenían (default de archivo o override de comportamiento); solo se
  eliminaron/renombraron nodos duplicados o fusionados.

Método aplicado (solo dos tácticas permitidas por la tarea):
1. **Eliminar duplicados exactos** (misma aserción/comportamiento cubierto por
   otro test que permanece).
2. **Fusionar N casos similares en un solo test** (loop/tabla dentro de una
   función) preservando **todas** las aserciones originales.

Reducción neta de guardrails: **79** = 99 nodos antiguos reagrupados/eliminados
menos 20 nodos nuevos (los 20 conservan todas las aserciones de los 99; además
5 pruebas movidas a nodos existentes). Resumen por táctica:
- Parámetros/fusión de casos similares: 60 nodos viejos → 9 nodos nuevos (neto -51).
- Duplicados exactos eliminados: 4 nodos (neto -4).
- Fusiones de guards estáticos sobre el mismo archivo/función: 35 nodos viejos → 11 nodos nuevos (neto -24).

---

## Inventario 1:1 por test antiguo → nodo/lugar nuevo → tier

### 1. `tests/api/test_router_service_map.py` (static)

`test_router_only_uses_its_service_allowlist[...]` (13 parámetros) y
`test_router_does_not_import_frontends_or_engine[...]` (13 parámetros) se
fusionan en dos tests con loop sobre `_router_files()`. Cada router conserva sus
dos aserciones (allowlist de servicios y ausencia de imports frontend/engine).

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/api/test_router_service_map.py::test_router_only_uses_its_service_allowlist[conversations.py]` | `tests/api/test_router_service_map.py::test_router_only_uses_its_service_allowlist` | static | Loop sobre routers; misma aserción de allowlist |
| `...::test_router_only_uses_its_service_allowlist[events.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[health.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[identity.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[metrics.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[models.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[pairing.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[permissions.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[prompts.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[sessions.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[settings.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[status.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_only_uses_its_service_allowlist[workdir.py]` | `...::test_router_only_uses_its_service_allowlist` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[conversations.py]` | `tests/api/test_router_service_map.py::test_router_does_not_import_frontends_or_engine` | static | Loop sobre routers; misma aserción de imports prohibidos |
| `...::test_router_does_not_import_frontends_or_engine[events.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[health.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[identity.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[metrics.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[models.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[pairing.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[permissions.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[prompts.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[sessions.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[settings.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[status.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |
| `...::test_router_does_not_import_frontends_or_engine[workdir.py]` | `...::test_router_does_not_import_frontends_or_engine` | static | Ídem |

### 2. `tests/test_flet_gateway_sources_drift.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_gateway_sources_drift.py::test_mapping_fields_match_the_dataclass[_summary]` | `tests/test_flet_gateway_sources_drift.py::test_mapping_fields_match_the_dataclass` | static | Loop sobre `_MAPPINGS`; mismas aserciones de campos DTO↔dataclass |
| `...::test_mapping_fields_match_the_dataclass[_session_info]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_message]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_status]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_model_snapshot]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_model_option]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_model_group]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_entry]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |
| `...::test_mapping_fields_match_the_dataclass[_listing]` | `...::test_mapping_fields_match_the_dataclass` | static | Ídem |

### 3. `tests/test_flet_data_boundary.py` (architecture)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_data_boundary.py::test_data_modules_import_headless[flet_app.data]` | `tests/test_flet_data_boundary.py::test_data_modules_import_headless` | architecture | Loop sobre `_DATA_MODULES`; mismas sondas `probe_import` y aserciones |
| `...::test_data_modules_import_headless[flet_app.data.state]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.sidebar]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.session_switch]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.status_strip]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.model_selector]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.explorer]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.event_pump]` | `...::test_data_modules_import_headless` | architecture | Ídem |
| `...::test_data_modules_import_headless[flet_app.data.gateway_sources]` | `...::test_data_modules_import_headless` | architecture | Ídem |

### 4. `tests/test_config_server_guard.py` (architecture)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_config_server_guard.py::test_allow_remote_env_values_enable_the_opt_in[1]` | `tests/test_config_server_guard.py::test_allow_remote_env_values_enable_the_opt_in` | architecture | Loop sobre los 5 valores; mismas aserciones de `returncode` y `True` |
| `...::test_allow_remote_env_values_enable_the_opt_in[true]` | `...::test_allow_remote_env_values_enable_the_opt_in` | architecture | Ídem |
| `...::test_allow_remote_env_values_enable_the_opt_in[yes]` | `...::test_allow_remote_env_values_enable_the_opt_in` | architecture | Ídem |
| `...::test_allow_remote_env_values_enable_the_opt_in[TRUE]` | `...::test_allow_remote_env_values_enable_the_opt_in` | architecture | Ídem |
| `...::test_allow_remote_env_values_enable_the_opt_in[ Yes ]` | `...::test_allow_remote_env_values_enable_the_opt_in` | architecture | Ídem |
| `...::test_other_allow_remote_env_values_disable_the_opt_in[]` | `...::test_other_allow_remote_env_values_disable_the_opt_in` | architecture | Loop sobre los 4 valores; mismas aserciones de `returncode` y `False` |
| `...::test_other_allow_remote_env_values_disable_the_opt_in[0]` | `...::test_other_allow_remote_env_values_disable_the_opt_in` | architecture | Ídem |
| `...::test_other_allow_remote_env_values_disable_the_opt_in[false]` | `...::test_other_allow_remote_env_values_disable_the_opt_in` | architecture | Ídem |
| `...::test_other_allow_remote_env_values_disable_the_opt_in[no]` | `...::test_other_allow_remote_env_values_disable_the_opt_in` | architecture | Ídem |

### 5. `tests/api/test_import_headless.py` (architecture)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/api/test_import_headless.py::test_import_api_without_flet_available` | `tests/api/test_import_headless.py::test_import_api_is_headless_and_flet_free` | architecture | Ejecuta ambas sondas (flet bloqueado + entorno normal) con todas las aserciones |
| `tests/api/test_import_headless.py::test_import_api_in_this_environment_does_not_load_flet` | `tests/api/test_import_headless.py::test_import_api_is_headless_and_flet_free` | architecture | Ídem |

### 6. `tests/test_config_failfast.py` (architecture)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_config_failfast.py::test_import_telegram_config_with_invalid_value_is_deferred` | `tests/test_config_failfast.py::test_import_telegram_config_defers_invalid_and_empty_values` | architecture | Loop `("not-a-number", "")`; aserción rc 0 preservada |
| `tests/test_config_failfast.py::test_import_telegram_config_with_empty_value_is_deferred` | `tests/test_config_failfast.py::test_import_telegram_config_defers_invalid_and_empty_values` | architecture | Ídem |
| `tests/test_config_failfast.py::test_non_numeric_env_value_exits_with_code_1` | `tests/test_config_failfast.py::test_invalid_allow_list_exits_with_code_1_on_load` | architecture | Loop `("not-a-number", "")`; rc 1 + mensaje `ALLOWED_CHAT_IDS inválido` preservados |
| `tests/test_config_failfast.py::test_empty_env_value_exits_with_code_1` | `tests/test_config_failfast.py::test_invalid_allow_list_exits_with_code_1_on_load` | architecture | Ídem (el caso vacío también lo cubre `tests/test_seam_support.py::test_run_python_can_override_the_allow_list_to_trigger_failfast`) |
| `tests/test_config_failfast.py::test_valid_env_value_loads_cleanly` | `tests/test_config_split.py::test_load_telegram_config_returns_typed_config` | architecture | Duplicado de cobertura: con `ALLOWED_CHAT_IDS=111,222` carga y valida `allowed_chat_ids == (111, 222)` y `max_message_length == 4000` |

### 7. Duplicados exactos eliminados (cobertura en test existente)

| Old nodeid | New nodeid / location | Tier | Justificación behavior→cobertura restante |
|---|---|---|---|
| `tests/api/test_api_boundary.py::test_services_source_has_no_transport_or_frontend_imports` | `tests/test_core_isolation_boundary.py::test_services_package_imports_no_frontends_or_transport` | static | Ambas llaman `find_import_offenders(services/, {telegram, flet, frontends, api, fastapi, uvicorn})`; aserción idéntica |
| `tests/test_frontend_boundary.py::test_http_adapter_is_core_and_engine_free` | `tests/gateway/test_adapter_boundary.py::test_gateway_adapter_boundaries` | static | Mismo `gateway/http.py` ∩ `{services, api, opencode} == ∅`; la aserción sigue en el test fusionado |
| `tests/test_composition.py::test_composition_module_is_ptb_free` | `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` | architecture | `services.composition` está en el loop y se afirma `loaded == set()` (sin telegram/flet/frontends), más estricto que solo `telegram` |
| `tests/test_workdir_service.py::test_workdir_service_is_ptb_free` | `tests/test_core_isolation_boundary.py::test_core_modules_are_ptb_free` | architecture | `services.workdir_service` está en el loop con `loaded == set()`; misma protección |

### 8. `tests/test_flet_disconnect_wiring.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_disconnect_wiring.py::test_main_does_not_reference_the_abort_guard` | `tests/test_flet_disconnect_wiring.py::test_main_wiring_is_abort_free_and_starts_the_sse_pump` | static | Aserción de tokens prohibidos preservada |
| `...::test_main_starts_the_sse_pump` | `...::test_main_wiring_is_abort_free_and_starts_the_sse_pump` | static | Aserciones `FletEventPump` y `pump.run` preservadas |
| `...::test_main_keeps_the_resilience_module_abort_free_in_this_path` | `...::test_main_wiring_is_abort_free_and_starts_the_sse_pump` | static | Aserción `DisconnectGuard(` ausente preservada |

### 9. `tests/test_flet_disconnect_ast.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_disconnect_ast.py::test_on_page_disconnect_does_not_abort_or_run_task` | `tests/test_flet_disconnect_ast.py::test_main_disconnect_handlers_and_permissions_policy` | static | Aserciones de `DisconnectGuard`/`abort`/`run_task` preservadas |
| `...::test_on_page_close_stops_the_pump_without_aborting` | `...::test_main_disconnect_handlers_and_permissions_policy` | static | Aserciones de `DisconnectGuard`/`abort`/`cancel` preservadas |
| `...::test_main_never_registers_a_core_permission_presenter` | `...::test_main_disconnect_handlers_and_permissions_policy` | static | Aserciones `permission_router`/`add_presenter` ausentes preservadas |

### 10. `tests/test_flet_uses_submit.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_uses_submit.py::test_flet_on_send_calls_gateway_submit` | `tests/test_flet_uses_submit.py::test_flet_on_send_contract` | static | Aserción `submit` presente preservada |
| `...::test_flet_on_send_passes_session_and_client_msg_id` | `...::test_flet_on_send_contract` | static | Aserciones de keywords `session` y `client_msg_id` preservadas |
| `...::test_flet_on_send_does_not_build_the_core_or_run_inline` | `...::test_flet_on_send_contract` | static | Aserciones de `execute`/`authorize_request`/`build_prompt_stack`/`AllowAllGate` preservadas |
| `...::test_flet_on_send_uses_the_reason_based_conflict_copy` | `...::test_flet_on_send_contract` | static | Aserción de `reason_notice` preservada |

### 11. `tests/test_flet_workdir_wiring.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_flet_workdir_wiring.py::test_workdir_peers_is_queried_from_the_gateway` | `tests/test_flet_workdir_wiring.py::test_workdir_notice_wiring` | static | Aserción `workdir_peers` en `refresh_workdir_notice` preservada |
| `...::test_on_send_evaluates_the_workdir_notice_before_submit` | `...::test_workdir_notice_wiring` | static | Orden refresh<submit y ausencia de `workdir_peers`/`evaluate` preservados |
| `...::test_workdir_notice_uses_the_first_occurrence_state_machine` | `...::test_workdir_notice_wiring` | static | Aserciones `evaluate` y `WorkdirPeerNoticeState` preservadas |
| `...::test_cli_badge_follows_the_backend` | `tests/test_flet_workdir_wiring.py::test_send_and_explorer_ui_wiring` | static | Aserción de `build_chat_screen(cli_mode=...)` preservada |
| `...::test_busy_copy_is_chosen_by_reason_with_retry_after` | `...::test_send_and_explorer_ui_wiring` | static | Aserciones de keywords `retry_after`/`limit` preservadas |
| `...::test_after_explorer_select_loads_the_last_session_or_a_new_chat` | `...::test_send_and_explorer_ui_wiring` | static | Aserciones de `last_session_name`, `select_session`/`new_chat` y orden refresh<last preservadas |

### 12. `tests/test_closeout.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_closeout.py::test_main_tracks_window_resize` | `tests/test_closeout.py::test_closeout_source_wiring_and_no_run_thread` | static | Aserciones `on_resize`/`set_width`/`set_height` preservadas |
| `...::test_status_refresh_icon_refreshes_sessions_and_status` | `...::test_closeout_source_wiring_and_no_run_thread` | static | Aserción del bloque `on_status_refresh`→`refresh_all` preservada |
| `...::test_flet_app_never_calls_run_thread` | `...::test_closeout_source_wiring_and_no_run_thread` | static | Escaneo de `run_thread` preservado |

### 13. `tests/test_component_tokens.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_component_tokens.py::test_components_have_no_hardcoded_hex_colors` | `tests/test_component_tokens.py::test_components_are_token_only_and_service_free` | static | Aserción de hex colors preservada |
| `...::test_components_import_no_services_at_runtime` | `...::test_components_are_token_only_and_service_free` | static | Aserción de imports de `services` preservada |
| `...::test_components_use_the_design_system` | `...::test_components_are_token_only_and_service_free` | static | Aserción de `flet_app.core.design_system` preservada |

### 14. `tests/gateway/test_adapter_boundary.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/gateway/test_adapter_boundary.py::test_http_gateway_is_core_api_and_engine_free` | `tests/gateway/test_adapter_boundary.py::test_gateway_adapter_boundaries` | static | Aserción http ∩ `{services, api, opencode}` preservada |
| `...::test_extras_protocol_is_dependency_light` | `...::test_gateway_adapter_boundaries` | static | Aserción extras ∩ `{services, api, opencode}` preservada |
| `...::test_in_process_adapter_is_the_services_allowlist` | `...::test_gateway_adapter_boundaries` | static | Aserción `services in in_process` preservada |

### 15. `tests/gateway/test_ocp.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/gateway/test_ocp.py::test_frontends_do_not_import_concrete_adapters` | `tests/gateway/test_ocp.py::test_frontends_and_handlers_depend_on_the_seam` | static | Escaneo de `_SCAN_DIRS` preservado |
| `...::test_handlers_depend_on_the_seam_not_an_adapter` | `...::test_frontends_and_handlers_depend_on_the_seam` | static | Escaneo de `handlers/` preservado |

### 16. `tests/test_env_example.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_env_example.py::test_lists_every_variable_the_app_reads` | `tests/test_env_example.py::test_env_example_contract` | static | Aserción `keys == EXPECTED_KEYS` preservada |
| `...::test_has_no_real_looking_secret` | `...::test_env_example_contract` | static | Placeholders vacíos y regex anti-secretos preservados |
| `...::test_permission_timeout_defaults_to_infinite` | `...::test_env_example_contract` | static | Aserción `OPENCODE_PERMISSION_TIMEOUT=0` preservada |
| `...::test_required_defaults_are_documented` | `...::test_env_example_contract` | static | Defaults documentados preservados |

### 17. `tests/test_import_scan.py` (static)

| Old nodeid | New nodeid / location | Tier | Cobertura restante |
|---|---|---|---|
| `tests/test_import_scan.py::test_reports_plain_and_from_imports` | `tests/test_import_scan.py::test_import_scan_contract` | static | Aserción `imported_modules == {os, a, pathlib, json}` preservada |
| `...::test_ignores_comments_strings_and_docstrings` | `...::test_import_scan_contract` | static | Aserción `imported_modules == {os}` preservada |
| `...::test_ignores_relative_imports` | `...::test_import_scan_contract` | static | Aserción `imported_modules == set()` preservada |
| `...::test_find_import_offenders_flags_only_real_imports` | `...::test_import_scan_contract` | static | Aserciones de `find_import_offenders` preservadas |

---

## Tests nuevos de teardown (tarea 3.9, no son dedupe)

| New nodeid / location | Tier | Qué verifica |
|---|---|---|
| `tests/integration/test_server_teardown.py::test_running_api_teardown_closes_port_and_leaves_no_task` | integration | Tras `running_api`: puerto cerrado y re-bindeable, sin task `api_server` pendiente, sin hijos de multiprocessing, sin hilos nuevos |
| `tests/integration/test_server_teardown.py::test_running_api_teardown_releases_port_on_body_failure` | integration | El `finally` de `running_api` libera el puerto también cuando el cuerpo del test lanza excepción |

## Actualización de archivos de clasificación/métricas

- `tests/pyramid_classification.py`: se eliminaron de `OVERRIDES` los 3 nodos
  borrados (`test_services_source_has_no_transport_or_frontend_imports`,
  `test_composition_module_is_ptb_free`, `test_workdir_service_is_ptb_free`);
  `SNAPSHOT_COUNTS` actualizado a unit 884, component 468, integration 389,
  architecture 43, static 37, e2e 0 (T=1821).
- `tests/test_pyramid_metrics.py` y `tests/pyramid_metrics_core.py`: eliminada la
  excepción `KNOWN_GAP` (tarea 3.8 cumplida); se conservan las bandas estándar
  `G/T` ≤5% verde, 5–8% warning, >8% bloqueante y el gate duro.
- `tests/integration/test_server_teardown.py` entra por `path_default` como
  `integration`; no requiere override.
