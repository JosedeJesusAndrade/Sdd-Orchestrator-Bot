# Private-attribute assertions inventory — tasks 6.2 + 6.3

Scope: private attribute/method/constant assertions replaced with public behavior (or kept as documented exceptions) in the 15 files of tasks 6.2 (lote A) and 6.3 (lote B), change `test-pyramid-hardening`.

No product code was changed. No nodeids were renamed/added/removed. No tier/classification map changes were needed.

## Summary

| Lote | File | Replaced | Exceptions kept |
|---|---|---|---|
| 6.2 | `tests/test_composition.py` | 6 tests | 8 tests (wiring identity) |
| 6.2 | `tests/services/test_session_stats_port.py` | 4 tests | 0 |
| 6.2 | `tests/services/test_concurrency_guard.py` | 8 tests (all private setup/guard asserts) | 0 |
| 6.2 | `tests/services/test_turn_context.py` | 13 tests | 2 tests (private setup only; assertions public) |
| 6.2 | `tests/test_chat_view.py` | helper + 7 tests (capture/cancel/backend release) | 0 |
| 6.2 | `tests/test_telegram_permission_presenter.py` | 4 tests (`_sent`/`_deferred` internals) | 0 |
| 6.3 | `tests/test_opencode_server_manager.py` | 8 tests (`_process`/`_owned`/`_spawn_directory`) | 0 |
| 6.3 | `tests/test_resilience.py` | 3 tests (`_running`/`_backends`/`_server_busy`/capture) | 0 |
| 6.3 | `tests/test_session_views.py` | 2 tests (`_column`) | 0 |
| 6.3 | `tests/test_search_placeholder.py` | 1 test (`_SWEEP_OFFSET`/`_REST_OFFSET`) | 0 |
| 6.3 | `tests/test_pull_request_service.py` | 1 test (`_resolve`) | 0 |
| 6.3 | `tests/test_concurrency_config.py` | 2 tests (`_concurrency_policy` type) | 0 |
| 6.3 | `tests/api/test_errors.py` | 1 test (`_MAPPED_EXCEPTION_TYPES`) | 0 |
| 6.3 | `tests/api/test_bot_lifecycle.py` | 0 | 5 tests (`_start_api`/`_stop_api` seam) |
| 6.3 | `tests/api/test_config.py` | 2 tests (`_bounded_int`) | 5 tests (`_flag`/`_int`/`_float`/`_csv`) |

## Per-file detail

### `tests/test_composition.py`

**Replaced**
- `test_core_stack_is_frozen`: `core.__setattr__("start_time", 0.0)` → direct assignment `core.start_time = 0.0` (still `FrozenInstanceError`).
- `test_session_service_gets_the_history_catalog`: `session_service._catalog is core.agent_sessions` → public `session_service.adopt()` invokes `core.agent_sessions.get_session` (recorded) and persists the catalog title/`real_id` (observed via `core.session_store.get_session`).
- `test_conversations_service_shares_the_core_pieces`: `conversations_service._agent_sessions/_session_service/_session_store is core.*` → public `list_conversations()` calls `core.agent_sessions.list_sessions`, prunes the inactive empty draft via the shared `session_service`/store, and returns the engine summary plus the active draft.
- `test_effective_workdir_resolver_is_built_on_the_core_seams`: `effective_workdir._store is core.session_store` / `._catalog is core.agent_sessions` → public `resolve()` observes a `set_chat_setting` written to the core store; public `resolve_for()` observes the directory returned by `core.agent_sessions.get_session`.
- `test_model_catalog_is_wired_to_the_core_seams`: `_store`, `_sources == ["http", "cli", "aliases"]`, `http_source._client is core.server_client` → public `model_catalog.list()` with `core.server_client.list_providers` stubbed returns `source == "http"`, the provider option, and `is_default` driven by `core.session_store.set_model`.
- `test_sessions_directory_is_injected`: `agent._directory(None) == project.as_posix()` → public `agent.list_sessions()` sends SQL scoped to `s.directory = '<project>'` to the injected DB adapter.

**Exceptions kept**
- `test_prompt_service_is_wired_to_the_core_pieces` (`_store`/`_factory` identity): wiring identity is the invariant; `PromptService` has no public accessor and proving it behaviorally would require a full turn.
- `test_effective_workdir_is_injected_into_the_four_consumers` (`_effective_workdir`/`_agent_sessions` identity): same resolver/agent identity across four consumers; no public getter; behavior would require orchestrating prompts/status/git.
- `test_model_catalog_skips_http_without_a_server_client` (`_sources` names): fallback-chain composition has no public accessor; behaviorally probing it would invoke the CLI subprocess.
- `test_injected_server_client_is_wired_into_the_backend` (`backend._client` identity): injection identity is the contract; no public accessor.
- `test_server_mode_builds_a_permission_router` (`router._timeout`, `backend._permission_handler` identity): router timeout has no public getter; bound handler identity is wiring.
- `test_injected_permission_port_is_wired_without_a_router` (`backend._permission_handler` identity): port→backend wiring identity; no public accessor.
- `test_session_service_gets_injected_infra_callables` (`_fetch_sessions`/`_session_stats`/`_invalidate` identity; now references public `default_session_stats`): injected infra identity is the invariant; defaults are behaviorally equivalent.
- `test_health_service_gets_injected_fetch_sessions` (`_fetch_sessions` identity): no public accessor; default fetcher is behaviorally equivalent.

### `tests/services/test_session_stats_port.py`

**Replaced**
- `test_default_stats_runs_zero_sql_for_invalid_ids` / `test_default_stats_queries_a_valid_id`: call public `default_session_stats` instead of the private `_default_session_stats` alias (same invariants: zero SQL for invalid ids; two valid-id queries).
- `test_default_callables_are_wired_when_not_injected`: `service._fetch_sessions/_session_stats/_invalidate is _default_*` → public behavior: `discover()` uses `persistence.sessions.fetch_opencode_sessions`; `create()` calls `invalidate_opencode_sessions_cache`; `enrich()` queries `opencode.client.query_opencode_db`.
- `test_default_session_stats_exposes_a_public_alias`: private alias identity + `service._session_stats is default_session_stats` → public `default_session_stats(...)` and default `service.enrich(...)` both return the query result (4 total queries).

**Exceptions kept**: none.

### `tests/services/test_concurrency_guard.py`

**Replaced**
- `test_same_session_is_session_busy`: `_running` injection + `_concurrency_guard == "session_busy"` → two background `submit()` calls on a blocked Event backend; second is rejected with `reason == "session_busy"`.
- `test_distinct_clients_share_the_global_ceiling`: `_running`/`_server_busy` injection + `_concurrency_guard` → three concurrent background submits across clients (`total_active_turns() == 3`); fourth distinct session rejected `concurrency_limit`.
- `test_stale_server_busy_false_does_not_count_or_block`: `_server_busy[stale] = False/True` + `_concurrency_guard` → public `reconcile()` against an idle server client yields busy False, not running, zero active; a live blocked turn counts 1 and blocks the next submit.
- `test_sub_cap_off_only_the_global_limit_applies`: `_running` ×4 + `_concurrency_guard` → four concurrent same-client background submits (`active_turns == 4`); fifth admitted.
- `test_sub_cap_on_limits_a_single_client`: `_running` ×2 + `_concurrency_guard` → two same-client submits accepted; third rejected `concurrency_limit`; another client accepted.
- `test_two_concurrent_submits_cannot_double_claim_the_last_slot`: `tasks = list(service._running.values()); gather(tasks)` → release blocked backend and wait `total_active_turns() == 0`; public concurrent submit/rejection assertions preserved.
- `test_telegram_is_rejected_when_the_global_slot_is_full`: private `_running` injection → occupying background submit on blocked backend; Telegram handler is rejected; backend call count unchanged; cleanup via public total-active drain.
- Removed test helper `_running` and unused `SessionTurnKey` import.

**Exceptions kept**: none.

### `tests/services/test_turn_context.py`

**Replaced**
- `test_turn_context_is_frozen_and_snapshots_settings`, `test_capture_resolves_origin_workdir_and_settings`, `test_capture_allows_a_null_real_id_draft`, `test_capture_preserves_an_explicit_turn_id`, `test_capture_sanitizes_empty_model_and_non_positive_timeout`, `test_capture_blank_name_falls_back_to_active`: `service._capture_turn_context(...)` → public `submit()` with `execute` patched to capture the public `TurnContext`; `ctx.__setattr__` → direct assignment `ctx.model = ...`.
- `test_capture_rejects_an_unknown_explicit_session_name`: `_capture_turn_context` → public `submit(..., "ghost", ...)` raising `SessionNotFoundError`.
- `test_maps_are_keyed_per_session`: `_running` poke → background submit with parked execute; public `is_local_running`/`is_running`.
- `test_running_sessions_isolates_per_session`: `_running` pokes → three parked background submits; public `running_sessions`/`any_running`.
- `test_concurrency_guard_is_global_and_per_session`: `_running` + `_concurrency_guard` → background submit then public submit rejections (`session_busy`, `concurrency_limit`) and public `active_turns`/`active_keys`.
- `test_concurrency_guard_admits_distinct_sessions_under_limit`: `_server_busy`/`_reserved`/`_running` + `_concurrency_guard` → parked background submits; public `active_turns`, `max_concurrent_turns`, `parallel_enabled`, and submit outcomes.
- `test_total_active_turns_unions_every_conversation`: `_running`/`_server_busy`/`_reserved` pokes → three parked background submits across conversations; public `total_active_turns`/`active_turns`.

**Exceptions kept (setup only; assertions were already public)**
- `test_active_session_names_includes_reserved_and_server_busy`: pokes `_running`/`_server_busy`/`_reserved`; the assertion is public (`active_session_names`), but reserved and server-busy-without-local intermediate states are not independently injectable through the public API (public `reconcile` aborts a server-busy orphan instead of caching it as busy).
- `test_server_busy_is_tracked_per_session`: pokes `_server_busy`; assertions are public (`is_running`/`running_sessions`), but a server-busy flag without a local task is normalized/aborted by public `reconcile`, so the cached flag is the only seam for this state.

### `tests/test_chat_view.py`

**Replaced**
- `_execute` helper: `_capture_turn_context` + `execute` → public `submit_active()` (asserts `accepted`).
- `test_success_lifecycle_start_update_send_finish`, `test_failure_lifecycle_errors_without_send_or_finish`, `test_string_conversation_id_end_to_end`: stdout return assertions from private-context execution → public submission acceptance plus observable view delivery (`view.sent` contains expected content; errors/sent assertions unchanged).
- `test_cancel_before_execution_calls_error_cancelado` / `test_cancel_before_execution_stops_progress_task`: `service._cancel.add(...)` + private capture → background `submit()`, public `service.cancel(..., "default") is True`, wait for terminal view error and `total_active_turns() == 0`; existing no-phantom-ticks window preserved.
- `test_f3_each_conversation_gets_own_backend_and_isolated_cancel`: `_capture_turn_context`, `_backends[key]` lookups, `service._backends == {}` → background submits with parallel limit 2; backends identified by recorded prompt; public `cancel`; view outcomes; release proven via `weakref` + `gc.collect()` after clearing the tracker.
- `test_f3_backend_released_after_execution`: `service._backends == {}` → `weakref` to the created backend + `gc.collect()` after clearing the tracker.

**Exceptions kept**: none.

### `tests/test_telegram_permission_presenter.py`

**Replaced**
- `test_show_fans_out_and_stores_every_message_id`: `presenter._sent[request.id] == [...]` → public `resolve()` edits all chat/message ids with the expected text.
- `test_click_racing_the_send_still_edits_the_message`: `request.id not in presenter._sent` → second `resolve()` is a no-op (edit count unchanged).
- `test_click_during_the_first_send_resolves_every_later_message`: `_sent` membership + `_deferred == {}` → second resolve no-op; re-showing the same request id stays open (no stale deferred resolution) and a later resolve edits the new 3 messages.
- `test_resolve_edits_message_and_removes_keyboard`: `request.id not in presenter._sent` → second resolve is a no-op (edit count unchanged).

**Exceptions kept**: none.

### `tests/test_opencode_server_manager.py`

**Replaced**
- `test_start_is_idempotent_while_process_alive`: `manager._process = fake` → public `start()` spawns once; second `start()` does not spawn (`len(calls) == 1`).
- `test_stop_is_noop_when_not_owned`: `_process`/`_owned = False` setup → public `ensure_running()` adopts a healthy server (`is_owned is False`); `stop()` spawns/terminates nothing.
- `test_stop_terminates_owned_process`: `_process`/`_owned = True` setup → public `start()` then `stop()`; process terminated and ownership cleared.
- `test_stop_kills_the_tree_on_windows`: `_process`/`_owned` setup + exact-call assertion → public `start()` then `stop()`; last spawn call is `taskkill /F /T /PID 777`, process not `terminate()`d, ownership cleared.
- `test_stop_survives_wait_timeout_on_windows`: `_process`/`_owned` + `manager._process is process` → public `start()`/`stop()`; asserts `manager.pid == 778`, `is_owned is True`, and `opencode_server_stop_unconfirmed`.
- `test_stop_keeps_ownership_when_taskkill_fails`: same setup/assertion pattern → public `start()`/`stop()`; asserts `manager.pid == 779`, `is_owned is True`, and both events logged.
- `test_start_remembers_the_spawn_directory`: `manager._spawn_directory == ...` → public `start(directory=...)` then `restart()`; both spawns use the conversation cwd.
- `test_restart_respawns_in_the_remembered_directory`: `_spawn_directory = ...` injection → public `start(directory=...)` then `restart()`; respawn cwd is the remembered directory.

**Exceptions kept**: none.

### `tests/test_resilience.py`

**Replaced**
- `test_disconnect_with_running_prompt_aborts_the_server_turn`: `_running`/`_backends` injection + `_server_busy.get(turn) is False` → public `execute()` with public `TurnContext` and raising backend; `abort_on_disconnect()` returns True, backend cancel called once, server abort called, then `is_running() is False` and `total_active_turns() == 0`.
- `test_disconnect_abort_logs_info_not_error`: `_capture_turn_context` → public `TurnContext` + `execute()`; log assertions unchanged.
- `test_reconcile_keeps_a_live_local_turn_untouched`: `_running[turn] = task` → real `execute()` running with public `TurnContext`; `reconcile()` returns busy True / no stale abort; live turn cancelled cleanly afterwards.

**Exceptions kept**: none.

### `tests/test_session_views.py`

**Replaced**
- `test_view_for_is_lazy_and_cached_per_session`: `view_a._column is registry.column_for("chat-1")` → async public `view_a.send(...)` writes into `column_for("chat-1")` and not `column_for("chat-2")`.
- `test_reset_clears_a_sessions_turns_and_rebuilds_its_view`: `rebuilt._column is column` → async public `rebuilt.send(...)` writes into the same column.

**Exceptions kept**: none.

### `tests/test_search_placeholder.py`

**Replaced**
- `test_search_shimmer_sweeps_once_and_resets`: `module._SWEEP_OFFSET` / `module._REST_OFFSET` exact constant comparisons → capture initial offset; assert `sweep()` moves the offset and sets `animate_offset`; second sweep is idempotent; `reset()` restores the initial offset. Removed `search_placeholder as module` import.

**Exceptions kept**: none.

### `tests/test_pull_request_service.py`

**Replaced**
- `test_subprocess_runner_accepts_a_dynamic_resolver`: `runner._resolve() == "gh"` + private resolver call count → async public `runner.run("C:/repo", "pr", "status")` with `asyncio.create_subprocess_exec` stubbed; asserts executable `"gh"`, resolver called once, and `CommandResult`.

**Exceptions kept**: none.

### `tests/test_concurrency_config.py`

**Replaced**
- `test_composition_defaults_the_sub_cap_off`: `isinstance(core.prompt_service._concurrency_policy, GlobalLimitPolicy)` → public: `API_PER_CLIENT_MAX_CONCURRENT_TURNS=None` with global limit 5 admits 3 concurrent sessions of the same client (no sub-cap).
- `test_composition_wires_the_sub_cap_decorator`: `isinstance(..., PerClientCapPolicy)` → public: per-client cap 2; two same-client submits accepted, third rejected `concurrency_limit`, another client accepted.

**Exceptions kept**: none.

### `tests/api/test_errors.py`

**Replaced**
- `test_invalid_model_is_mapped_explicitly`: `InvalidModelError in errors_module._MAPPED_EXCEPTION_TYPES` → public HTTP endpoint raising `InvalidModelError` returns 422 with `code == "invalid_value"` and `kind == "settings"` (plus existing `map_exception` assertion). Removed unused `api.errors` module import.

**Exceptions kept**: none.

### `tests/api/test_bot_lifecycle.py`

**Exceptions kept (5 tests)**
- `test_start_api_is_a_noop_when_disabled`, `test_start_api_installs_on_the_current_loop`, `test_stop_api_cancels_and_awaits`, `test_stop_api_without_task_is_a_noop`, `test_stop_api_does_not_fail_on_a_finished_task`: drive `bot._start_api` / `bot._stop_api`, the explicit underscore entry/exit seam for embedded API lifecycle. Public `run_bot()` requires PTB polling/signal wiring, so there is no public behavior seam without starting the bot; `test_api_is_off_by_default` exercises public `api.config.API_ENABLED`. Kept as documented exceptions (design named `_start_api`/`_stop_api` as the minimal entry seam).

**Replaced**: none in this file.

### `tests/api/test_config.py`

**Replaced**
- `test_max_concurrent_turns_valid_range_is_accepted`: `core_config._bounded_int(...)` for `"1"`, `"8"`, `None` → public `core_config.normalize_max_concurrent_turns("1"/"8"/None)`.
- `test_max_concurrent_turns_invalid_falls_back_and_warns`: `core_config._bounded_int(...)` for `"0"`, `"9"`, `"x"` → public `core_config.normalize_max_concurrent_turns(...)` returns 3 and emits 3 WARN events.

**Exceptions kept (5 tests)**
- `test_flag_parses_true_and_false_values`, `test_int_invalid_falls_back_and_warns`, `test_float_invalid_falls_back_and_warns`, `test_flag_invalid_falls_back_and_warns`, `test_csv_parses_and_drops_blanks`: directly exercise private generic env-parsing helpers `_flag`, `_int`, `_float`, `_csv`. Their only public exposure is import-time `API_*` constants; converting them would require fresh-interpreter architecture probes (changing tier/classification) or a product public alias. Public behavior is covered by `test_api_defaults`, `test_api_config_reexports_match_core`, and `test_import_with_invalid_env_never_exits`. Kept as documented exceptions to avoid product changes/classification churn.

## Product seams

None. No production code was modified.
