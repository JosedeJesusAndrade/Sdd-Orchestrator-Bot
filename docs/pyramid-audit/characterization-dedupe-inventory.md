# Inventario 1:1 de dedupe de characterization (tarea 6.1)

Cambio: `test-pyramid-hardening` — Fecha: 2026-12-16 — Modo: `engram`

Alcance: 6 archivos `tests/test_characterization_{config,pr,session_info,session_routing,voice,wdir}.py`
(100 tests parametrizados al inicio). Mapeo **por test** (no por archivo). Dedupe
conservador: solo se eliminaron tests cuya aserción/comportamiento exacto ya está
cubierto por un test de comportamiento existente; el resto se conserva con su tier
del mapa vigente `tests/pyramid_classification.py` (sin mover marcadores).

> Nota de tiers: el inventario vigente (post política (a) + re-auditoría Phase 1a)
> registra para los 6 archivos **12 unit, 88 component, 0 integration** (los 31
> `integration` originales de wdir/pr/voice/config se liberaron a `component` por
> política (a); ver `summary.md`). Los supervivientes conservan el tier del mapa:
> **12 unit, 84 component, 0 integration**.

## Resumen por archivo

| Archivo | Antes | Kept | Removed | Merged | Después | Tiers (después) |
|---|---:|---:|---:|---:|---:|---|
| `tests/test_characterization_config.py` | 22 | 22 | 0 | 0 | 22 | 22 component |
| `tests/test_characterization_pr.py` | 19 | 19 | 0 | 0 | 19 | 11 unit + 8 component |
| `tests/test_characterization_session_info.py` | 15 | 15 | 0 | 0 | 15 | 15 component |
| `tests/test_characterization_session_routing.py` | 18 | 14 | 4 | 0 | 14 | 14 component |
| `tests/test_characterization_voice.py` | 12 | 12 | 0 | 0 | 12 | 1 unit + 11 component |
| `tests/test_characterization_wdir.py` | 14 | 14 | 0 | 0 | 14 | 14 component |
| **Total** | **100** | **96** | **4** | **0** | **96** | **12 unit + 84 component** |

## Conteos globales before → after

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
| `unit / B` | 884/1746 = 50.63% | 884/1742 = 50.75% | +0.12 pp |
| `component / B` | 468/1746 = 26.80% WARN | 464/1742 = 26.64% WARN | -0.16 pp |
| `integration / B` | 394/1746 = 22.57% | 394/1742 = 22.62% | +0.05 pp |
| Gate `(unit+component)/B` | 1352/1746 = 77.43% PASS | 1348/1742 = 77.38% PASS | -0.05 pp |
| `G/T` | 81/1831 = 4.42% PASS | 81/1827 = 4.43% PASS | +0.01 pp |
| `E/T` | 4/1831 = 0.22% PASS | 4/1827 = 0.22% PASS | 0.00 pp |

## Eliminados (4) y cobertura que los reemplaza

| Old nodeid | Decisión | Covering behavior test nodeid | Tier old → covering | Justificación / aserción cubierta |
|---|---|---|---|---|
| `tests/test_characterization_session_routing.py::test_delete_keeps_the_opencode_history` | removed | `tests/test_session_service.py::test_delete_keeps_opencode_history_and_returns_the_outcome` (líneas 753-777) | component → unit | Mismo contrato real `SessionService.delete` con store fake: `DeleteOutcome(deleted_name, opencode_kept=True, opencode_id)`, `store.deleted == [(key, name)]`, y `asyncio.create_subprocess_exec` con cero llamadas. El test de comportamiento además afirma `store.sessions == []` e invalidación de caché (`invalidations == [True]`). |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[LIST]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[LIST]` (líneas 56-58) | component → unit | Mismos parámetros `["LIST", "List", "lIsT"]`; afirma `parse_session_command([raw]) == SessionCommand(SessionCommandKind.LIST)`. El dispatch de `list` queda cubierto por `tests/test_session_commands.py::test_dispatch_list_returns_the_snapshot` (líneas 174-181) y por el test conservado `test_list_dispatches_to_list_with_discovered`. |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[List]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[List]` (líneas 56-58) | component → unit | Ídem: mismo caso `"List"` → `SessionCommand(LIST)`; dispatch cubierto por `test_dispatch_list_returns_the_snapshot` + handler conservado. |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[lIsT]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[lIsT]` (líneas 56-58) | component → unit | Ídem: mismo caso `"lIsT"` → `SessionCommand(LIST)`; dispatch cubierto por `test_dispatch_list_returns_the_snapshot` + handler conservado. |

No hubo fusiones (`merged = 0`): toda la cobertura de los 4 eliminados ya existía
en tests de comportamiento ejecutables; no se alteraron otros archivos de test ni
se debilitó ninguna aserción.

## Inventario por test (100 filas)

### `tests/test_characterization_config.py` (22 kept / 0 removed / 0 merged; todos `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_config.py::test_no_args_lists_effective_settings` | kept | — | component | Render único del handler `/config` (`modelo:`, `timeout:`, `provider:`, `workdir:`); `SettingsService.get` defaults cubierto por `tests/test_settings_service.py::test_get_returns_defaults_when_store_is_empty` (64-74), pero ningún test de comportamiento renderiza la salida del comando. |
| `tests/test_characterization_config.py::test_single_key_reads_the_current_value` | kept | — | component | Render único `timeout = \`12\`` y `set_calls == []`; `get_value` cubierto por `test_get_value_returns_stored_value` (232-235) pero formato de handler único. |
| `tests/test_characterization_config.py::test_sets_timeout_with_specific_confirmation` | kept | — | component | Copia única del handler `timeout → 500s`; persistencia/validación cubierta por `test_set_timeout_coerces_to_int_and_persists` (112-120) pero render único. |
| `tests/test_characterization_config.py::test_key_is_lowercased_before_lookup` | kept | — | component | Normalización única de mayúsculas en handler (`MODEL` → `model`) y respuesta `model → \`deepseek/deepseek-v4-pro\``; no hay test de comportamiento que pase la clave en mayúsculas. |
| `tests/test_characterization_config.py::test_sets_workdir_through_the_single_writer` | kept | — | component | Render único `workdir → \`...\`` + wiring `SettingsService`→`WorkdirService.select`; `test_set_workdir_delegates_to_select` (275-292) cubre servicio pero no el output del handler. |
| `tests/test_characterization_config.py::test_invalid_workdir_renders_its_specific_copy[args0-CONFIG_INVALID_WORKDIR_OUTSIDE]` | kept | — | component | Copia única del handler keyed por `WorkdirFailureKind.OUTSIDE_ROOT` (`CONFIG_INVALID_WORKDIR_OUTSIDE`) sin persistir; mapeo de copia en `tests/test_workdir_failure_copy.py::test_copy_for_each_kind_is_unchanged[OUTSIDE_ROOT-...]` (41-44) y validación en `test_set_workdir_outside_home_is_rejected` (322-334), pero render del handler único. |
| `tests/test_characterization_config.py::test_invalid_workdir_renders_its_specific_copy[args1-CONFIG_INVALID_WORKDIR_NOT_FOUND]` | kept | — | component | Copia única del handler para `NOT_FOUND` (`CONFIG_INVALID_WORKDIR_NOT_FOUND`) sin persistir; mapeo en `test_workdir_failure_copy.py::test_copy_for_each_kind_is_unchanged[NOT_FOUND-...]` y validación en `test_set_workdir_missing_is_rejected` (337-349), pero render único. |
| `tests/test_characterization_config.py::test_sets_provider_with_generic_confirmation` | kept | — | component | Render único `provider → \`opencode\``; validación/persistencia en `test_set_provider_known_is_accepted_and_persisted` (382-394), pero copia del handler única. |
| `tests/test_characterization_config.py::test_accepts_timeout_at_the_bounds[1]` | kept | — | component | Cota inferior `1` vía handler + `set_calls == [(telegram_key(CHAT_ID), "timeout", 1)]`; `test_set_timeout_accepts_valid_values_at_bounds` (202-208) no prueba `1` (solo 300/86400) y usa `conv(42)`; wiring/key del handler único. |
| `tests/test_characterization_config.py::test_accepts_timeout_at_the_bounds[86400]` | kept | — | component | Cota superior `86400` vía handler + `set_calls` con `telegram_key(CHAT_ID)`; aceptación de `86400` cubierta por `test_set_timeout_accepts_valid_values_at_bounds` (202-208), pero key/canal del handler único. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[0]` | kept | — | component | Copia única `CONFIG_INVALID_TIMEOUT` + `set_calls == []`; valor `0` cubierto en servicio por `test_set_timeout_non_positive_raises_and_does_not_persist` (177-187), pero render del handler único. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[-5]` | kept | — | component | Copia única `CONFIG_INVALID_TIMEOUT` + no persiste; `-5` cubierto por `test_set_timeout_non_positive_raises_and_does_not_persist` (177-187), render único. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[abc]` | kept | — | component | Copia única `CONFIG_INVALID_TIMEOUT` + no persiste; `abc` cubierto por `test_set_timeout_non_numeric_raises_and_does_not_persist` (164-174), render único. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[12.5]` | kept | — | component | Copia única `CONFIG_INVALID_TIMEOUT` + no persiste; `12.5` cubierto por `test_set_timeout_non_numeric_raises_and_does_not_persist` (164-174), render único. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[86401]` | kept | — | component | Edge único `86401` (justo sobre el límite; `test_set_timeout_above_upper_bound_raises_and_does_not_persist` 190-199 solo prueba `999999`) + copia única del handler. |
| `tests/test_characterization_config.py::test_invalid_timeout_reports_and_does_not_persist[999999]` | kept | — | component | Copia única `CONFIG_INVALID_TIMEOUT` + no persiste; `999999` cubierto por `test_set_timeout_above_upper_bound_raises_and_does_not_persist` (190-199), render único. |
| `tests/test_characterization_config.py::test_unknown_key_reports_and_does_not_persist` | kept | — | component | Copia única `CONFIG_UNKNOWN_KEY.format(key="theme")` + `set_calls == []`; validación en `test_set_unknown_key_raises_and_does_not_write` (211-219), pero render del handler único. |
| `tests/test_characterization_config.py::test_config_model_changes_the_effective_model` | kept | — | component | Render único `model → \`deepseek/deepseek-v4-pro\`` + listing posterior; modelo efectivo cubierto por `test_set_model_updates_the_effective_model_read_by_prompts` (142-161), pero render/listing del handler únicos. |
| `tests/test_characterization_config.py::test_model_command_still_sets_the_effective_model` | kept | — | component | Handler `/model` único (`flash` → `deepseek/deepseek-flash`, copia `` `...` `` y modelo efectivo); `test_set_model_resolves_aliases[flash-deepseek/deepseek-flash]` cubre el servicio, no el handler. |
| `tests/test_characterization_config.py::test_model_command_no_longer_resolves_m27` | kept | — | component | Edge específico: `/model m27` persiste el literal `m27`; `tests/test_config_split.py::test_dangling_minimax_aliases_are_gone` (146-157) cubre `resolve_model("m27") == "m27"`, pero ningún test de comportamiento ejercita `model_command` con `m27`. |
| `tests/test_characterization_config.py::test_help_command_has_no_dangling_minimax_aliases` | kept | — | component | `help_command` tiene texto hardcodeado propio (no usa `get_strings().HELP_TEXT`); guard único de copia renderizada. |
| `tests/test_characterization_config.py::test_locale_help_text_has_no_dangling_minimax_aliases` | kept | — | component | Copia única de locale `get_strings().HELP_TEXT` sin `m27`; ningún test de comportamiento afirma `HELP_TEXT`. |

### `tests/test_characterization_pr.py` (19 kept / 0 removed / 0 merged; 11 `unit`, 8 `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_pr.py::test_sanitize_branch_name_formats_title[Add Login Page-add-login-page]` | kept | — | unit | Única cobertura directa de `sanitize_branch_name` para espacios/mayúsculas; `test_new_branch_name_uses_sanitized_slug_and_short_suffix` (67-75) solo verifica prefijo/sufijo indirectamente. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_formats_title[Hello, World!-hello-world]` | kept | — | unit | Única cobertura de puntuación (`Hello, World!` → `hello-world`). |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_formats_title[fix  double   spaces-fix-double-spaces]` | kept | — | unit | Única cobertura de colapso de espacios múltiples. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_formats_title[keep_underscore-and-dash-keep_underscore-and-dash]` | kept | — | unit | Única cobertura de preservación de `_` y `-`. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_truncates_to_fifty_chars` | kept | — | unit | Única cobertura de truncado a 50 caracteres. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_falls_back_to_update[]` | kept | — | unit | Única cobertura del fallback `update` para título vacío. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_falls_back_to_update[!!!]` | kept | — | unit | Única cobertura del fallback para título sin caracteres válidos. |
| `tests/test_characterization_pr.py::test_sanitize_branch_name_falls_back_to_update[   ]` | kept | — | unit | Única cobertura del fallback para solo espacios. |
| `tests/test_characterization_pr.py::test_run_git_command_decodes_strips_and_pipes` | kept | — | unit | Única cobertura de `SubprocessCommandRunner.run("git", ...)` (decode utf-8, strip stdout/stderr, `cwd`, `PIPE`); `test_pull_request_service.py` solo cubre `_resolve` (101-112) y runners fake. |
| `tests/test_characterization_pr.py::test_run_git_command_replaces_invalid_utf8` | kept | — | unit | Edge único: reemplazo `errors="replace"` (`caf\xe9` → `caf\ufffd`) y `stderr` vacío cuando es `None`. |
| `tests/test_characterization_pr.py::test_run_gh_command_uses_resolved_executable` | kept | — | unit | Única cobertura de resolver dinámico ejecutado al construir args (`lambda: "C:/fake/gh.exe"`). |
| `tests/test_characterization_pr.py::test_pr_happy_path_runs_all_stages` | kept | — | component | Flujo único completo de 5 etapas git + `gh pr create`, sufijo hex de 4 chars, borrado de `CHANGELOG.md` y copia del sender (`📦 Creando PR`, `✅ PR creada exitosamente.`, URL); `test_create_uses_the_injected_runners` (78-99) solo cubre las 2 primeras llamadas. |
| `tests/test_characterization_pr.py::test_pr_defaults_title_and_body_without_changelog` | kept | — | component | Edge único: defaults `Update from Telegram` / `PR generated via Telegram Bot.` y fallback a stdout sin URL. |
| `tests/test_characterization_pr.py::test_pr_nothing_to_commit_returns_to_main` | kept | — | component | Edge único: `nothing to commit` → copia `No hay cambios para commitear`, sin `gh` y `checkout main` final. |
| `tests/test_characterization_pr.py::test_pr_stage_failures_map_to_typed_messages[results0-\u274c Error creando rama:]` | kept | — | component | Mapeo único de fallo en `checkout` a copia `❌ Error creando rama:` + sin `gh`. |
| `tests/test_characterization_pr.py::test_pr_stage_failures_map_to_typed_messages[results1-\u274c Error en git add:]` | kept | — | component | Mapeo único de fallo en `git add` a `❌ Error en git add:` + sin `gh`. |
| `tests/test_characterization_pr.py::test_pr_stage_failures_map_to_typed_messages[results2-\u274c Error en commit:]` | kept | — | component | Mapeo único de fallo en `commit` a `❌ Error en commit:` + sin `gh`. |
| `tests/test_characterization_pr.py::test_pr_stage_failures_map_to_typed_messages[results3-\u274c Error en push:]` | kept | — | component | Mapeo único de fallo en `push` a `❌ Error en push:` + sin `gh`. |
| `tests/test_characterization_pr.py::test_pr_gh_failure_reports_without_returning_to_main` | kept | — | component | Edge único: fallo de `gh` reporta `❌ Error creando PR:` y no ejecuta `checkout main` (4 llamadas git). |

### `tests/test_characterization_session_info.py` (15 kept / 0 removed / 0 merged; todos `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_session_info.py::test_info_uses_explicit_name` | kept | — | component | Render único `Sesión: other`, `ses_123` y `enriched == ["ses_123"]`; resolución de servicio cubierta por `tests/test_session_commands.py::test_get_info_uses_the_explicit_name` (296-305), render único. |
| `tests/test_characterization_session_info.py::test_info_falls_back_to_the_active_session` | kept | — | component | Render único `Sesión: active-one`; fallback de servicio cubierto por `test_get_info_falls_back_to_the_active_session` (308-314), render único. |
| `tests/test_characterization_session_info.py::test_info_falls_back_to_default_when_no_active_session` | kept | — | component | Render único `Sesión: default`; fallback de servicio cubierto por `test_get_info_falls_back_to_default` (317-322), render único. |
| `tests/test_characterization_session_info.py::test_info_reports_not_found` | kept | — | component | Copia única `La sesión \`default\` no existe.` + `enriched == []`; `test_get_info_missing_raises_with_the_resolved_name` (325-333) cubre excepción, no el render. |
| `tests/test_characterization_session_info.py::test_info_truncates_long_ids_to_24_chars` | kept | — | component | Formato único del handler: IDs >24 chars truncados a `[:24] + "..."`. |
| `tests/test_characterization_session_info.py::test_info_keeps_ids_of_exactly_24_chars` | kept | — | component | Edge único de frontera: 24 chars exactos sin `...`. |
| `tests/test_characterization_session_info.py::test_info_shows_placeholder_without_an_id` | kept | — | component | Render único `(sin ID aún)`. |
| `tests/test_characterization_session_info.py::test_info_without_last_used_shows_nunca` | kept | — | component | Render único `Último uso: nunca`. |
| `tests/test_characterization_session_info.py::test_info_with_valid_last_used_uses_relative_time` | kept | — | component | Formato único `hace 2h 30min`. |
| `tests/test_characterization_session_info.py::test_info_with_malformed_last_used_falls_back_to_raw_value` | kept | — | component | Fallback único `Último uso: not-a-date`. |
| `tests/test_characterization_session_info.py::test_info_truncates_created_timestamp_to_19_chars` | kept | — | component | Formato único `Creada: 2026-05-19T00:00:00` (truncado a 19 chars). |
| `tests/test_characterization_session_info.py::test_info_keeps_the_missing_created_marker` | kept | — | component | Render único `Creada: —`. |
| `tests/test_characterization_session_info.py::test_info_renders_enrichment_fields` | kept | — | component | Render único de `Mensajes en BD: 3`, `Creada (BD): ...`, `Modelo (BD): ...` + `enriched == ["ses_1"]`; servicio cubierto por `tests/test_session_service.py::test_enrich_uses_real_columns_and_normalizes_values` (802-831), render único. |
| `tests/test_characterization_session_info.py::test_info_omits_enrichment_lines_when_absent` | kept | — | component | Render único de omisión de líneas `Mensajes en BD`/`Creada (BD)`/`Modelo (BD)`. |
| `tests/test_characterization_session_info.py::test_info_includes_the_session_title_and_prompt_count` | kept | — | component | Render único `Título: My title` y `Prompts: 9` + `store.list_calls == [telegram_key(CHAT_ID)]`. |

### `tests/test_characterization_session_routing.py` (14 kept / 4 removed / 0 merged; todos `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_session_routing.py::test_no_args_shows_usage_without_dispatch` | kept | — | component | Copia única `SESSION_USAGE` y gate de no-dispatch; parseo vacío cubierto por `tests/test_session_commands.py::test_parse_empty_args_is_bare_usage` (61-62), render único. |
| `tests/test_characterization_session_routing.py::test_new_dispatches_to_create` | kept | — | component | Copia única `creada y activada` + llamada `create` con `telegram_key`; dispatch cubierto por `test_dispatch_new_creates_and_returns_the_session` (155-162), render/wiring único. |
| `tests/test_characterization_session_routing.py::test_new_without_name_shows_usage` | kept | — | component | Copia única `SESSION_NEW_USAGE`; outcome de uso cubierto por `test_dispatch_new_without_name_is_usage` (165-171), render único. |
| `tests/test_characterization_session_routing.py::test_list_dispatches_to_list_with_discovered` | kept | — | component | Copia única `SESSION_LIST_EMPTY` + llamada `list` con `telegram_key`; dispatch cubierto por `test_dispatch_list_returns_the_snapshot` (174-181), render único. |
| `tests/test_characterization_session_routing.py::test_switch_dispatches_to_switch` | kept | — | component | Copia única `Sesión cambiada a \`other\`` + llamada `switch`; dispatch cubierto por `test_dispatch_switch_returns_the_session` (184-193), render único. |
| `tests/test_characterization_session_routing.py::test_switch_without_name_shows_usage` | kept | — | component | Copia única `SESSION_SWITCH_USAGE`; outcome cubierto por `test_dispatch_switch_without_name_is_usage` (196-202), render único. |
| `tests/test_characterization_session_routing.py::test_delete_dispatches_to_delete` | kept | — | component | Copia única `Sesión \`other\` eliminada` + `store.deleted`; dispatch cubierto por `test_dispatch_delete_returns_the_deleted_name_and_id` (205-214), render único. |
| `tests/test_characterization_session_routing.py::test_delete_keeps_the_opencode_history` | removed | `tests/test_session_service.py::test_delete_keeps_opencode_history_and_returns_the_outcome` (753-777) | component → unit | Duplicado exacto de comportamiento de servicio: mismo `SessionService.delete` real (store fake) con `DeleteOutcome(deleted_name, opencode_kept=True, opencode_id)`, `store.deleted == [(key, name)]`, y cero `asyncio.create_subprocess_exec`; el test que queda además afirma `store.sessions == []` e invalidación de caché. |
| `tests/test_characterization_session_routing.py::test_delete_without_name_shows_usage` | kept | — | component | Copia única `SESSION_DELETE_USAGE`; outcome cubierto por `test_dispatch_delete_without_name_is_usage` (217-223), render único. |
| `tests/test_characterization_session_routing.py::test_info_reads_the_store_and_enriches` | kept | — | component | Wiring único del handler con `SessionService.get_info` real (enrich stub): `store.list_calls == [KEY]` y `service.calls == [("enrich", "ses_x")]`; resolución/dispatch cubiertos por separado en `test_session_commands.py` (226-242, 296-305), wiring de handler único. |
| `tests/test_characterization_session_routing.py::test_discover_dispatches_to_discover` | kept | — | component | Copia única `SESSION_DISCOVER_EMPTY` + llamada `discover`; dispatch cubierto por `test_dispatch_discover_returns_the_sessions` (245-251), render único. |
| `tests/test_characterization_session_routing.py::test_adopt_dispatches_with_id_and_name` | kept | — | component | Copia única `adoptada` + llamada `adopt` con `telegram_key`; dispatch cubierto por `test_dispatch_adopt_returns_the_adopted_name` (254-269), render único. |
| `tests/test_characterization_session_routing.py::test_adopt_without_arguments_shows_usage` | kept | — | component | Copia única `Uso: /session adopt <id> <nombre>`; outcome cubierto por `test_dispatch_adopt_without_arguments_is_usage` (272-280), render único. |
| `tests/test_characterization_session_routing.py::test_adopt_with_placeholder_name_is_rejected` | kept | — | component | Guard view-level único (`_ADOPT_PLACEHOLDER`, `Reemplazá \`<nombre>\``); ningún test de comportamiento ejerce el placeholder. |
| `tests/test_characterization_session_routing.py::test_unknown_subcommand_reports_it` | kept | — | component | Copia única `SESSION_UNKNOWN_SUB.format(sub="frobnicate")`; parseo/dispatch cubiertos por `test_parse_unknown_subcommand_carries_the_raw_value` (65-68) y `test_dispatch_unknown_is_usage` (283-290), render único. |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[LIST]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[LIST]` (56-58) | component → unit | Mismo caso `"LIST"`; `parse_session_command([raw]) == SessionCommand(LIST)` cubierto por el parser. Dispatch `list` cubierto por `test_dispatch_list_returns_the_snapshot` (174-181) + `test_list_dispatches_to_list_with_discovered` conservado. |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[List]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[List]` (56-58) | component → unit | Mismo caso `"List"`; `parse_session_command([raw]) == SessionCommand(LIST)` cubierto por el parser. Dispatch `list` cubierto por `test_dispatch_list_returns_the_snapshot` (174-181) + handler conservado. |
| `tests/test_characterization_session_routing.py::test_subcommand_is_case_insensitive[lIsT]` | removed | `tests/test_session_commands.py::test_parser_is_case_insensitive[lIsT]` (56-58) | component → unit | Mismo caso `"lIsT"`; `parse_session_command([raw]) == SessionCommand(LIST)` cubierto por el parser. Dispatch `list` cubierto por `test_dispatch_list_returns_the_snapshot` (174-181) + handler conservado. |

### `tests/test_characterization_voice.py` (12 kept / 0 removed / 0 merged; 1 `unit`, 11 `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_voice.py::test_transcribe_without_api_key_skips` | kept | — | unit | Aserción única de logging `"transcribe_voice_skip" in logger.events`; `tests/test_transcription_service.py::test_disabled_service_skips_without_calling_the_port` (34-39) cubre `None` + puerto no llamado, pero no el evento. |
| `tests/test_characterization_voice.py::test_transcribe_returns_the_stripped_transcript` | kept | — | component | Única cobertura de `WhisperTranscriber`/OpenAI: `model="whisper-1"`, `response_format="text"`, contenido del archivo, `.strip()` y log `transcribe_voice`; el test de servicio solo usa `TranscriberPort` fake. |
| `tests/test_characterization_voice.py::test_transcribe_empty_response_returns_none` | kept | — | component | Edge único: respuesta `""` de OpenAI → `None`. |
| `tests/test_characterization_voice.py::test_transcribe_whitespace_response_is_empty_string` | kept | — | component | Edge único: respuesta `"   \n"` truthy → `""` (no `None`). |
| `tests/test_characterization_voice.py::test_transcribe_api_error_maps_to_api_error_event` | kept | — | component | Mapeo único de error API: evento `api_error` con `provider="openai"` y `status=500`. |
| `tests/test_characterization_voice.py::test_transcribe_generic_error_maps_to_voice_transcribe_error` | kept | — | component | Mapeo único de error genérico: evento `voice_transcribe_error` con `error_type="RuntimeError"`; `test_port_failure_returns_none` (42-46) solo cubre `None`. |
| `tests/test_characterization_voice.py::test_transcribe_import_error_maps_to_voice_transcribe_error` | kept | — | component | Rama única `ImportError` (módulo `openai` sin `AsyncOpenAI`) → `voice_transcribe_error` con `error_type="ImportError"`. |
| `tests/test_characterization_voice.py::test_voice_delegates_transcript_to_prompt_service` | kept | — | component | Único test de `handle_voice`: delega a `submit_active` con `telegram_key`, `TelegramChatView` y edita `"Transcripción:"`; no hay tests de comportamiento del handler de voz. |
| `tests/test_characterization_voice.py::test_voice_too_short_reports_without_transcribing` | kept | — | component | Guard único de duración: copia `El audio es muy corto, no se detectó voz.` sin transcribir ni enviar. |
| `tests/test_characterization_voice.py::test_voice_without_transcript_reports_failure` | kept | — | component | Copia única `No pude transcribir el audio` sin `submit_active`. |
| `tests/test_characterization_voice.py::test_voice_busy_prompt_reports_and_logs` | kept | — | component | Copia única `Ya hay un prompt en proceso` en respuesta busy. |
| `tests/test_characterization_voice.py::test_voice_generic_error_reports_and_logs` | kept | — | component | Copia única `Error al procesar el audio` + evento de log `voice_handler_error`. |

### `tests/test_characterization_wdir.py` (14 kept / 0 removed / 0 merged; todos `component`)

| Old nodeid | Decisión | Covering behavior test nodeid (si removed/merged) | Tier | Justificación (aserción/comportamiento) |
|---|---|---|---|---|
| `tests/test_characterization_wdir.py::test_list_discovers_git_dir_and_git_file` | kept | — | component | Copia única `Proyectos disponibles`, alias `` `alpha` ``/`` `beta` ``, omisión de `notgit`; descubrimiento de servicio cubierto por `tests/test_workdir_service.py::test_list_discovers_git_dir_and_git_file` (65-76), render único. |
| `tests/test_characterization_wdir.py::test_list_marks_the_current_workdir` | kept | — | component | Render único del marcador `🟢` en la línea del workdir actual; servicio cubierto por `test_list_marks_current_with_exact_string` (79-87), render único. |
| `tests/test_characterization_wdir.py::test_current_marker_uses_exact_path_string` | kept | — | component | Render único de la semántica case-sensitive (no `🟢` para `BETA`); servicio cubierto por `test_current_marker_is_case_sensitive` (90-97), render único. |
| `tests/test_characterization_wdir.py::test_list_without_projects_warns` | kept | — | component | Copia única `No se encontraron proyectos`; error de servicio cubierto por `test_list_without_projects_reports_no_projects` (100-106), copia única. |
| `tests/test_characterization_wdir.py::test_missing_root_reports_and_does_not_write` | kept | — | component | Copia única `Directorio no encontrado` + `set_calls == []`; error de servicio cubierto por `test_missing_root_reports` (202-212), copia única. |
| `tests/test_characterization_wdir.py::test_permission_error_reports` | kept | — | component | Copia única `Sin permisos para listar directorios` + `set_calls == []`; error de servicio cubierto por `test_permission_error_reports` (215-231), copia única. |
| `tests/test_characterization_wdir.py::test_switch_by_alias_persists_workdir` | kept | — | component | Render único `Workdir cambiado` + `set_calls == [(telegram_key(CHAT_ID), "workdir", str(beta))]`; servicio cubierto por `test_switch_by_alias_persists` (112-120), render/key unique. |
| `tests/test_characterization_wdir.py::test_switch_by_full_name_with_spaces` | kept | — | component | Handler único que une `["Alpha","Project"]` → `"Alpha Project"` y persiste `workdir`; servicio cubierto por `test_switch_by_full_name_with_spaces` (123-129) con query ya unido, wiring de args del handler único. |
| `tests/test_characterization_wdir.py::test_switch_is_case_insensitive` | kept | — | component | Persistencia vía handler (`store.settings["workdir"] == str(beta)`) para query `"BETA"`; resolución de servicio cubierta por `test_switch_is_case_insensitive` (132-138); aserción handler→store conservada. |
| `tests/test_characterization_wdir.py::test_switch_by_unique_partial_match` | kept | — | component | Persistencia vía handler para `"solo-p"`; resolución de servicio cubierta por `test_switch_by_unique_partial_match` (141-147); aserción handler→store conservada. |
| `tests/test_characterization_wdir.py::test_switch_to_a_git_file_project` | kept | — | component | Persistencia vía handler para proyecto con `.git` file; servicio cubierto por `test_switch_to_a_git_file_project` (150-156); aserción handler→store conservada. |
| `tests/test_characterization_wdir.py::test_ambiguous_partial_match_reports_candidates` | kept | — | component | Copia única `Múltiples coincidencias` + candidatos `alpha-one`/`alpha-two`; error de servicio cubierto por `test_ambiguous_partial_match_reports_candidates` (159-168), copia única. |
| `tests/test_characterization_wdir.py::test_short_alias_resolves_to_the_first_project` | kept | — | component | Persistencia vía handler del alias corto `alpha` → primer proyecto; edge de servicio cubierto por `test_short_alias_resolves_to_the_first_project` (171-178); aserción handler→store conservada. |
| `tests/test_characterization_wdir.py::test_unknown_project_reports_not_found` | kept | — | component | Copia única `Proyecto no encontrado` + `set_calls == []`; error de servicio cubierto por `test_unknown_project_reports_not_found` (181-188), copia única. |

## Verificación de preservación de cobertura

Los 4 nodos eliminados tienen test de comportamiento ejecutable presente:

1. `tests/test_session_service.py::test_delete_keeps_opencode_history_and_returns_the_outcome`
2. `tests/test_session_commands.py::test_parser_is_case_insensitive[LIST]`
3. `tests/test_session_commands.py::test_parser_is_case_insensitive[List]`
4. `tests/test_session_commands.py::test_parser_is_case_insensitive[lIsT]`

Y el dispatch de `list` que usaba el test de case-insensitive sigue cubierto por
`tests/test_session_commands.py::test_dispatch_list_returns_the_snapshot` y por
`tests/test_characterization_session_routing.py::test_list_dispatches_to_list_with_discovered`
(conservado). No se eliminó protección única: todos los supervivientes conservan
sus aserciones originales.
