"""Tracked behavior-based pytest category classification (source of truth for CI).

Generated from docs/pyramid-audit/classification_inventory.tsv after the Phase 0
behavior audit, the policy (a) release of tmp_path/FS-only tests, and the Phase 1a
borderline re-audit. Do not edit by hand without updating the audit inventory;
file-level defaults cover homogeneous files and per-test overrides cover mixed files.
Parametrized tests are keyed by their base nodeid (parameters stripped).
SNAPSHOT_COUNTS is the calibrated post-audit collection snapshot including the five
static guard tests in tests/test_pyramid_metrics.py (accounted for by the guard).
"""

from __future__ import annotations

# Current snapshot after tasks 3.8 (dedupe/merge), 3.9 (teardown tests), 3.3
# (batched import-boundary probes + seam_support helper test), Phase 1c
# tasks 4.0/4.1/4.2 (mid-stream cancellation teardown + real_service_stack flows),
# Phase 1d tasks 5.1-5.4 (opt-in e2e harness/smoke tests), Phase 2 task 6.1
# (characterization dedupe: 4 component tests removed from session_routing,
# covered by test_session_service/test_session_commands), telegram-as-api-client
# Phase 1 tasks 1.1-1.4 (chat token identity, admin endpoints, CLI + ChatTokenStore)
# and Phase 2 tasks 2.1-2.4 (extras DTOs/routes, additive prompt copy,
# SessionConvIndex registration), telegram-as-api-client Phase 3A tasks
# 3.1-3.2 (DTO-rendered Telegram view, HttpGateway extras + parity/error tests),
# and Phase 3B tasks 3.3-3.6 (Telegram event pump, turn renderer, permission
# consumer, container/handler wiring tests), telegram-as-api-client Phase 4
# tasks 4.1-4.4 (api_main lifecycle, bot.py pure HTTP client, ASGI Telegram HTTP
# integration, launchers/env guards), and Phase 5 tasks 5.1-5.5 (SSE
# reconnect/resync/restart behavioral tests, extras parity and protocol guards,
# migration/identity regression, InProcessGateway production-exclusion scans),
# and Phase 6 tasks 6.1-6.3 (docs copy guards for split/chat tokens/extras and
# stale in-process/embedded-API claims), plus the post-archive fix batch
# (S-01 SSE heartbeat propagation + pump liveness, S-02 loopback allowlist
# without testclient, S-03 legacy presenter shim removal, W-02 cross-platform
# ChatTokenStore hardening coverage), and the W-01 behavior re-audit moving
# pure parser/state/helper tests out of component into unit (engine-capacity
# JSON verdict parser, HealthService snapshot/version reads, FletEventPump
# reconnect state machine, SessionConvIndex/resolved_via, format_uptime,
# relative_time/message_count_label, _normalize_markdown):
# unit=998, component=448, integration=466, architecture=44, static=50, e2e=4
# (B=1912, G=94, E=4, T=2010).
# Plus g3-streaming-and-persistence F1/F2 (SQLite state DB + persistent
# idempotency; unit/component/integration): unit=1022, component=450,
# integration=473, architecture=44, static=50, e2e=4
# (B=1945, G=94, E=4, T=2043).
# Plus F3 (durable SSE event-log/replay/resync; test_sse_persistence component,
# delta sink unit, restart replay integration): unit=1024, component=464,
# integration=475, architecture=44, static=50, e2e=4
# (B=1963, G=94, E=4, T=2061).
# Plus Telegram pump control-frame cursor regression test (+1 unit):
# unit=1025, component=464, integration=475, architecture=44, static=50, e2e=4
# (B=1964, G=94, E=4, T=2062).
# Plus Flet pump control-frame cursor regression test (+1 unit):
# unit=1026, component=464, integration=475, architecture=44, static=50, e2e=4
# (B=1965, G=94, E=4, T=2063).
# Plus g3 streaming F4/F5 (core delta seam + API turn.delta emission:
# backend delta tests, PromptService propagation, ApiChatView coalescer/seq/
# flush, SSE delta live/replay/backpressure, config knob): +17 unit,
# +6 component: unit=1043, component=470, integration=475, architecture=44,
# static=50, e2e=4 (B=1982, G=94, E=4, T=2086).
# Plus g3 F6 clients (Flet/APK stream render/throttle/final, APK storage/
# lifecycle/retry, Telegram delta throttle/non-destructive edits/>4000/final,
# client streaming HTTP integration, knob/env tests): unit=1058,
# component=493, integration=478, architecture=44, static=51, e2e=4
# (B=2029, G=95, E=4, T=2128).
# Plus g3 F7 docs guard (APK doc preconditions/no-secrets check, +1 static):
# unit=1058, component=493, integration=478, architecture=44, static=52, e2e=4
# (B=2029, G=96, E=4, T=2129).
# Plus g3 W-01 fix (Flet ephemeral cursor exclusion + coalesced durable cursor
# persistence; +3 unit, +1 component): unit=1061, component=494, integration=478,
# architecture=44, static=52, e2e=4 (B=2033, G=96, E=4, T=2133).
# Plus apk-build-readiness P1 (static APK build-config guard; +10 static):
# unit=1061, component=494, integration=478, architecture=44, static=62, e2e=4
# (B=2033, G=106, E=4, T=2143).
# Plus apk-build-readiness P2 (contracts leaf + lazy api identity/closure guards:
# +2 unit in test_dto_source, +9 architecture in test_client_import_closure):
# unit=1063, component=494, integration=478, architecture=53, static=62, e2e=4
# (B=2035, G=115, E=4, T=2154).
# Plus apk-build-readiness P3 (client config store, runtime detection,
# onboarding exchange-only/prepare_client/screens: +25 unit, +21 component
# [20 in test_flet_onboarding + 1 workshop case in test_flet_apk_storage]):
# unit=1088, component=515, integration=478, architecture=53, static=62, e2e=4
# (B=2081, G=115, E=4, T=2200).
# Plus apk-build-readiness P4 (storage-safe logging, sidebar snapshot cache,
# startup budget, serial effect scheduler, pump pause/resume/auth stop:
# +24 unit, +1 component in test_flet_apk_storage, +2 architecture
# [test_storage_safety subprocess probes]):
# unit=1112, component=516, integration=478, architecture=55, static=62, e2e=4
# (B=2106, G=117, E=4, T=2227).
# Plus apk-build-readiness P5 (bounded chat pager, ListView on-demand, LRU
# registry/switcher, permission queue cap, Markdown cache/table bounded wrap/final
# Markdown/batch updates: +22 unit in test_memory_perf [new file, default unit],
# +3 component in test_message_bubble, +2 component in
# test_flet_permission_presenter):
# unit=1134, component=521, integration=478, architecture=55, static=62, e2e=4
# (B=2133, G=117, E=4, T=2254).
# Plus apk-build-readiness P6 (mobile layout viewport helpers, drawer
# SafeArea/width policy, touch targets >=48, responsive paddings, keyboard
# insets, scrollable dialogs: +6 unit overrides, +13 component in
# test_mobile_layout [new file, default component]):
# unit=1140, component=534, integration=478, architecture=55, static=62, e2e=4
# (B=2152, G=117, E=4, T=2273).
# Plus apk-build-readiness P7 (APK security guards: permissions,
# allowBackup/cleartext, TLS bypass AST scan, tracked keystores/secrets,
# workflows without native builds, package hygiene excludes:
# +5 static, +1 architecture [git ls-files probe override] in
# test_apk_security [new file, default static]):
# unit=1140, component=534, integration=478, architecture=56, static=67, e2e=4
# (B=2152, G=123, E=4, T=2279).
# Plus apk-build-readiness P8 (APK-first docs/ADR/workshop launcher guards:
# +3 static in test_documentation_copy [needles/stale/ADR 0003 + api docs],
# +1 static in test_launchers [run_workshop.bat dev-only], +1 static override
# in test_source_label [shared "📱 App" label read statically]):
# unit=1140, component=534, integration=478, architecture=56, static=72, e2e=4
# (B=2152, G=128, E=4, T=2284).
# Plus opencode-v2-migration characterization baseline (tests-only safety net;
# +65 unit across test_characterization_{backend_contract,cli_backend,
# history_mapping,manager_probe,model_catalog,persistence_db,
# prompt_resilience,wire_client}):
# unit=1205, component=534, integration=478, architecture=56, static=72, e2e=4
# (B=2217, G=128, E=4, T=2349).
# Plus opencode-v2-migration P1 (v2 client contract, manager health/version
# guard/config/spawn env, pure event/info seams: +36 unit):
# unit=1241, component=534, integration=478, architecture=56, static=72, e2e=4
# (B=2253, G=128, E=4, T=2385).
# Plus opencode-v2-migration P3 (v2 model catalog + CLI NDJSON characterization
# and follow-up edge tests; +27 unit):
# unit=1304, component=534, integration=478, architecture=56, static=72, e2e=4
# (B=2276, G=128, E=4, T=2448).
# Plus opencode-v2-migration P4 (v2 DB/discovery characterization +18 unit;
# test_opencode_db missing-DB no-CLI-fallback override reclassified from
# component to file-default integration):
# unit=1322, component=533, integration=479, architecture=56, static=72, e2e=4
# (B=2296, G=128, E=4, T=2466).
# Plus opencode-v2-migration P5 (engine validation v2 unit file +4 unit,
# health HTTP-error diagnostic +1 unit; static anti-v1/docs guard file +5
# static):
# unit=1327, component=533, integration=479, architecture=56, static=77, e2e=4
# (B=2301, G=133, E=4, T=2476).
# Plus bugfix/flet-resync-cursor + draft session-id propagation (+6 unit:
# Flet pump resync/cursor reset/stale-drop warnings + coalescer reset +2;
# PromptService draft session bind/log +2; +3 component: clear cursor store,
# resync stream render Markdown, bound permission routing; +1 integration:
# draft submit binds/registers created ses_):
# unit=1333, component=536, integration=480, architecture=56, static=77, e2e=4
# (B=2349, G=133, E=4, T=2486).
# Plus S-7 negative meta-test for the static anti-v1 guard scanner (+1 static):
# unit=1333, component=536, integration=480, architecture=56, static=78, e2e=4
# (B=2349, G=134, E=4, T=2487).
# Plus bugfix/flet-markdown-layout (bounded Markdown, no table-row wrapper;
# +2 component in test_message_bubble, test_memory_perf renames only):
# unit=1333, component=538, integration=480, architecture=56, static=78, e2e=4
# (B=2351, G=134, E=4, T=2489).
# Plus bugfix/v2-text-block-join (paragraph-separated text blocks in backend;
# +2 unit in test_opencode_server_backend):
# unit=1335, component=538, integration=480, architecture=56, static=78, e2e=4
# (B=2353, G=134, E=4, T=2491).
# Plus bugfix/telegram-token-provisioning (+7 unit in test_provision_chat_token,
# +2 component in test_authorized, +1 component in tests/api/test_bot_lifecycle):
# unit=1342, component=541, integration=480, architecture=56, static=78, e2e=4
# (B=2363, G=134, E=4, T=2501).
# Plus direct-execution regression (+2 architecture fresh-interpreter tests in
# test_provision_chat_token):
# unit=1342, component=541, integration=480, architecture=58, static=78, e2e=4
# (B=2363, G=136, E=4, T=2503).
# Plus bugfix/telegram-markdownv2-escape (+3 unit in test_utils, +4 component
# in test_telegram_adapter, +1 component each in test_commands_cancel_open,
# test_bot_start_backend and test_characterization_voice):
# unit=1345, component=548, integration=480, architecture=58, static=78, e2e=4
# (B=2373, G=136, E=4, T=2513).
SNAPSHOT_COUNTS: dict[str, int] = {
    # P2: +36 unit (v2 event normalization +5, history mapping +5,
    # v2 backend behavior +17, v2 API flow +7, adapted backend suite +2).
    # P3: +27 unit (v2 model catalog file +12, v2 CLI parsing file +13,
    # v2 backend permission re-dispatch +1, client list_providers envelope +1).
    # P4: +16 unit (v2 DB/discovery characterization file), +2 unit
    # (test_session_parse JSON cases); component -1 / integration +1
    # (test_opencode_db missing-DB test now file-default integration).
    # P5: +5 unit (test_engine_validation_v2 file +4, v2 client health 404
    # diagnostic +1); +5 static (test_opencode_v2_static_guards file).
    "unit": 1345,
    "component": 548,
    "integration": 480,
    "architecture": 58,
    "static": 78,
    "e2e": 4,
}

FILE_DEFAULT: dict[str, str] = {
    "tests/api/test_admin_chat_tokens.py": "integration",
    "tests/api/test_api_boundary.py": "architecture",
    "tests/api/test_api_main.py": "component",
    "tests/api/test_app.py": "component",
    "tests/api/test_auth.py": "integration",
    "tests/api/test_backpressure_terminal.py": "unit",
    "tests/api/test_bot_lifecycle.py": "component",
    "tests/api/test_boundary_validation.py": "integration",
    "tests/api/test_busy_409.py": "integration",
    "tests/api/test_chat_view.py": "component",
    "tests/api/test_config.py": "unit",
    "tests/api/test_crash_mid_turn.py": "unit",
    "tests/api/test_deps.py": "component",
    "tests/api/test_disconnect_survival.py": "component",
    "tests/api/test_errors.py": "unit",
    "tests/api/test_health.py": "integration",
    "tests/api/test_health_version_public.py": "integration",
    "tests/api/test_http_request_line.py": "integration",
    "tests/api/test_idempotency.py": "unit",
    "tests/api/test_idempotent_retry.py": "integration",
    "tests/api/test_import_headless.py": "architecture",
    "tests/api/test_isolation.py": "integration",
    "tests/api/test_keys.py": "unit",
    "tests/api/test_loop_integration.py": "component",
    "tests/api/test_metrics.py": "unit",
    "tests/api/test_middleware.py": "integration",
    "tests/api/test_pairing.py": "integration",
    "tests/api/test_permission_presenter.py": "component",
    "tests/api/test_permission_reconnect.py": "integration",
    "tests/api/test_permissions_ownership.py": "integration",
    "tests/api/test_process_guard.py": "integration",
    "tests/api/test_progress_coalesces.py": "unit",
    "tests/api/test_response_models.py": "integration",
    "tests/api/test_restart_resync.py": "integration",
    "tests/api/test_resume.py": "unit",
    "tests/api/test_route_contracts.py": "integration",
    "tests/api/test_router_service_map.py": "static",
    "tests/api/test_routes_auth.py": "integration",
    "tests/api/test_routes_conversations.py": "integration",
    "tests/api/test_routes_extras.py": "integration",
    "tests/api/test_routes_models.py": "integration",
    "tests/api/test_routes_permissions.py": "integration",
    "tests/api/test_routes_prompts.py": "integration",
    "tests/api/test_routes_sessions.py": "integration",
    "tests/api/test_routes_settings.py": "integration",
    "tests/api/test_routes_status.py": "integration",
    "tests/api/test_routes_workdir.py": "integration",
    "tests/api/test_schemas.py": "unit",
    "tests/api/test_single_loop_covives.py": "integration",
    "tests/api/test_sse_backpressure.py": "unit",
    "tests/api/test_sse_broker.py": "unit",
    "tests/api/test_sse_envelope.py": "unit",
    "tests/api/test_sse_logs.py": "unit",
    "tests/api/test_sse_persistence.py": "component",
    "tests/api/test_sse_replay.py": "unit",
    "tests/api/test_sse_resync.py": "unit",
    "tests/api/test_sse_sink.py": "unit",
    "tests/api/test_state_db.py": "unit",
    "tests/api/test_sse_stream.py": "unit",
    "tests/api/test_terminal_survives_overflow.py": "unit",
    "tests/api/test_tokens.py": "integration",
    "tests/api/test_turn_traceability.py": "component",
    "tests/api/test_validators.py": "unit",
    "tests/api/test_workdir_peers.py": "integration",
    "tests/e2e/test_engine_harness.py": "e2e",
    "tests/e2e/test_smoke_without_engine.py": "e2e",
    "tests/gateway/test_adapter_boundary.py": "static",
    "tests/gateway/test_dto_source.py": "unit",
    "tests/gateway/test_errors.py": "unit",
    "tests/gateway/test_extras_http.py": "component",
    "tests/gateway/test_identity_migration.py": "integration",
    "tests/gateway/test_ocp.py": "static",
    "tests/gateway/test_parity.py": "integration",
    "tests/gateway/test_protocol_types.py": "unit",
    "tests/gateway/test_sse_parser.py": "unit",
    "tests/integration/test_flet_http.py": "integration",
    "tests/integration/test_real_services_flow.py": "integration",
    "tests/integration/test_server_teardown.py": "integration",
    "tests/integration/test_telegram_gateway.py": "component",
    "tests/integration/test_telegram_http.py": "integration",
    "tests/services/test_concurrency_guard.py": "unit",
    "tests/services/test_permission_pending.py": "unit",
    "tests/services/test_persistence_origin.py": "integration",
    "tests/services/test_prompt_parallel_isolation.py": "unit",
    "tests/services/test_prompt_submit.py": "unit",
    "tests/services/test_session_stats_port.py": "unit",
    "tests/services/test_settings_model_validation.py": "unit",
    "tests/services/test_submit_active.py": "unit",
    "tests/services/test_turn_context.py": "unit",
    "tests/test_admin_handler.py": "component",
    "tests/test_agent_sessions.py": "unit",
    "tests/test_apk_build_config.py": "static",
    "tests/test_apk_security.py": "static",
    "tests/test_authorized.py": "component",
    "tests/test_backend_timeout.py": "unit",
    "tests/test_bot_lazy_api.py": "architecture",
    "tests/test_bot_lifecycle.py": "unit",
    "tests/test_bot_start_backend.py": "component",
    "tests/test_characterization_backend_contract.py": "unit",
    "tests/test_characterization_cli_backend.py": "unit",
    "tests/test_characterization_config.py": "component",
    "tests/test_characterization_history_mapping.py": "unit",
    "tests/test_characterization_manager_probe.py": "unit",
    "tests/test_characterization_model_catalog.py": "unit",
    "tests/test_characterization_persistence_db.py": "unit",
    "tests/test_characterization_pr.py": "unit",
    "tests/test_characterization_prompt_resilience.py": "unit",
    "tests/test_characterization_session_info.py": "component",
    "tests/test_characterization_session_routing.py": "component",
    "tests/test_characterization_voice.py": "component",
    "tests/test_characterization_v2_api_flow.py": "unit",
    "tests/test_characterization_v2_backend_behavior.py": "unit",
    "tests/test_characterization_v2_cli_parsing.py": "unit",
    "tests/test_characterization_v2_client_contract.py": "unit",
    "tests/test_characterization_v2_db_and_discovery.py": "unit",
    "tests/test_characterization_v2_event_normalization.py": "unit",
    "tests/test_characterization_v2_history_mapping.py": "unit",
    "tests/test_characterization_v2_manager_health.py": "unit",
    "tests/test_characterization_v2_model_catalog.py": "unit",
    "tests/test_characterization_wdir.py": "component",
    "tests/test_characterization_wire_client.py": "unit",
    "tests/test_chat_shell.py": "component",
    "tests/test_chat_token_store.py": "unit",
    "tests/test_chat_view.py": "component",
    "tests/test_client_import_closure.py": "architecture",
    "tests/test_closeout.py": "static",
    "tests/test_commands_cancel_open.py": "component",
    "tests/test_component_tokens.py": "static",
    "tests/test_composer_state.py": "component",
    "tests/test_composition.py": "integration",
    "tests/test_concurrency_config.py": "unit",
    "tests/test_config_failfast.py": "architecture",
    "tests/test_config_server_guard.py": "unit",
    "tests/test_config_split.py": "architecture",
    "tests/test_conversation_key.py": "unit",
    "tests/test_conversation_key_mint_sites.py": "component",
    "tests/test_conversations_service.py": "unit",
    "tests/test_core_isolation_boundary.py": "architecture",
    "tests/test_core_strings.py": "unit",
    "tests/test_design_system.py": "unit",
    "tests/test_documentation_copy.py": "static",
    "tests/test_drawer.py": "component",
    "tests/test_edit_mode.py": "component",
    "tests/test_effective_workdir.py": "unit",
    "tests/test_engine_capacity.py": "unit",
    "tests/test_env_example.py": "static",
    "tests/test_explorer_screen.py": "component",
    "tests/test_flet_apk_storage.py": "component",
    "tests/test_flet_data_boundary.py": "architecture",
    "tests/test_flet_data_controllers.py": "component",
    "tests/test_flet_disconnect_ast.py": "static",
    "tests/test_flet_disconnect_wiring.py": "static",
    "tests/test_flet_event_effects.py": "unit",
    "tests/test_flet_event_pump.py": "unit",
    "tests/test_flet_gateway_sources_drift.py": "static",
    "tests/test_flet_lifecycle.py": "integration",
    "tests/test_flet_lifecycle_policy.py": "unit",
    "tests/test_flet_onboarding.py": "component",
    "tests/test_flet_permission_presenter.py": "component",
    "tests/test_flet_render.py": "component",
    "tests/test_flet_stream_render.py": "component",
    "tests/test_flet_uses_submit.py": "static",
    "tests/test_flet_workdir_wiring.py": "static",
    "tests/test_footer_profile.py": "component",
    "tests/test_frontend_boundary.py": "static",
    "tests/test_frontend_gate.py": "unit",
    "tests/test_frontends_telegram_contracts.py": "component",
    "tests/test_handlers_boundary.py": "static",
    "tests/test_health_service.py": "unit",
    "tests/test_import_no_side_effects.py": "architecture",
    "tests/test_import_scan.py": "static",
    "tests/test_json_formatter.py": "unit",
    "tests/test_keyvalue_formatter.py": "unit",
    "tests/test_launchers.py": "static",
    "tests/test_log_exception.py": "unit",
    "tests/test_log_format_selection.py": "architecture",
    "tests/test_logger_propagation.py": "unit",
    "tests/test_memory_perf.py": "unit",
    "tests/test_message_bubble.py": "component",
    "tests/test_mobile_layout.py": "component",
    "tests/test_model_catalog.py": "unit",
    "tests/test_model_picker.py": "component",
    "tests/test_navigation.py": "component",
    "tests/test_opencode_db.py": "integration",
    "tests/test_opencode_v2_static_guards.py": "static",
    "tests/test_opencode_server_backend.py": "unit",
    "tests/test_opencode_server_client.py": "unit",
    "tests/test_opencode_server_manager.py": "unit",
    "tests/test_opencode_sessions.py": "unit",
    "tests/test_permission_callback.py": "component",
    "tests/test_permission_router.py": "unit",
    "tests/test_persistence.py": "integration",
    "tests/test_prompt_service_live_progress.py": "unit",
    "tests/test_provision_chat_token.py": "unit",
    "tests/test_pull_request_service.py": "unit",
    "tests/test_resilience.py": "unit",
    "tests/test_seam_support.py": "architecture",
    "tests/test_search_placeholder.py": "component",
    "tests/test_section_header.py": "component",
    "tests/test_session_backup.py": "integration",
    "tests/test_session_buckets.py": "unit",
    "tests/test_session_capture.py": "unit",
    "tests/test_session_commands.py": "unit",
    "tests/test_session_parse.py": "unit",
    "tests/test_session_service.py": "unit",
    "tests/test_session_store.py": "integration",
    "tests/test_session_store_migration.py": "integration",
    "tests/test_session_switch.py": "component",
    "tests/test_session_views.py": "component",
    "tests/test_settings_service.py": "unit",
    "tests/test_sidebar_tile.py": "component",
    "tests/test_source_label.py": "unit",
    "tests/test_startup_budget.py": "unit",
    "tests/test_status_service.py": "unit",
    "tests/test_status_strip.py": "component",
    "tests/test_storage_safety.py": "unit",
    "tests/test_switch_mid_turn.py": "integration",
    "tests/test_telegram_adapter.py": "component",
    "tests/test_telegram_busy_copy.py": "unit",
    "tests/test_telegram_event_pump.py": "unit",
    "tests/test_telegram_permission_consumer.py": "unit",
    "tests/test_telegram_permission_presenter.py": "component",
    "tests/test_telegram_turn_renderer.py": "unit",
    "tests/test_transcription_service.py": "unit",
    "tests/test_ui_strings.py": "unit",
    "tests/test_utils.py": "unit",
    "tests/test_workdir_failure_copy.py": "unit",
    "tests/test_workdir_paths.py": "unit",
    "tests/test_workdir_peers.py": "unit",
    "tests/test_workdir_service.py": "integration",
}

# Per-test overrides (base nodeid without parametrization).
OVERRIDES: dict[str, str] = {
    "tests/api/test_api_main.py::test_importing_api_main_does_not_load_telegram_or_flet": "architecture",
    "tests/api/test_auth.py::test_pairing_router_mounted_under_v1": "component",
    "tests/api/test_config.py::test_import_with_invalid_env_never_exits": "architecture",
    "tests/api/test_crash_mid_turn.py::test_restart_prompt_returns_202_after_stale_abort": "integration",
    "tests/api/test_errors.py::test_envelope_content_type_is_utf8_json": "component",
    "tests/api/test_errors.py::test_handler_emits_envelope_for_typed_error": "component",
    "tests/api/test_errors.py::test_unknown_route_returns_404_envelope": "component",
    "tests/api/test_errors.py::test_validation_error_returns_422_envelope": "component",
    "tests/api/test_loop_integration.py::test_installed_task_serves_a_request": "integration",
    "tests/api/test_permission_presenter.py::test_index_owns_follows_the_latest_registration": "unit",
    "tests/api/test_permission_presenter.py::test_index_register_get_forget": "unit",
    "tests/api/test_permission_presenter.py::test_resolved_via_labels": "unit",
    "tests/api/test_metrics.py::test_active_turns_is_pulled_from_the_core_at_scrape_time": "integration",
    "tests/api/test_metrics.py::test_api_chat_view_no_longer_owns_the_active_turns_gauge": "component",
    "tests/api/test_process_guard.py::test_second_process_is_rejected": "architecture",
    "tests/api/test_routes_auth.py::test_admin_gate_allows_loopback_and_rejects_remote": "unit",
    "tests/api/test_single_loop_covives.py::test_bot_entrypoint_no_longer_needs_nest_asyncio": "static",
    "tests/integration/test_flet_http.py::test_events_parses_frames_and_sends_last_event_id": "component",
    "tests/integration/test_flet_http.py::test_events_propagates_heartbeat_frames_between_payload_events": "component",
    "tests/services/test_concurrency_guard.py::test_telegram_is_rejected_when_the_global_slot_is_full": "component",
    "tests/services/test_concurrency_guard.py::test_telegram_turn_occupies_a_global_slot": "component",
    "tests/services/test_submit_active.py::test_submit_active_blank_bootstraps_the_default_session": "integration",
    "tests/test_agent_sessions.py::test_agent_sessions_module_is_ptb_free": "architecture",
    "tests/test_apk_security.py::test_no_keystores_secrets_or_env_files_tracked": "architecture",
    "tests/test_bot_lazy_api.py::test_api_main_source_has_no_telegram_or_flet_imports": "static",
    "tests/test_bot_lazy_api.py::test_bot_source_has_no_core_or_embedded_api_symbols": "static",
    "tests/test_bot_lazy_api.py::test_production_modules_do_not_use_in_process_gateway_or_legacy_presenter": "static",
    "tests/test_bot_lazy_api.py::test_run_bot_is_guarded_by_main": "static",
    "tests/test_characterization_pr.py::test_pr_defaults_title_and_body_without_changelog": "component",
    "tests/test_characterization_pr.py::test_pr_gh_failure_reports_without_returning_to_main": "component",
    "tests/test_characterization_pr.py::test_pr_happy_path_runs_all_stages": "component",
    "tests/test_characterization_pr.py::test_pr_nothing_to_commit_returns_to_main": "component",
    "tests/test_characterization_pr.py::test_pr_stage_failures_map_to_typed_messages": "component",
    "tests/test_characterization_voice.py::test_transcribe_without_api_key_skips": "unit",
    "tests/test_chat_view.py::test_string_conversation_id_end_to_end": "integration",
    "tests/test_concurrency_config.py::test_all_concurrency_limit_paths_agree": "integration",
    "tests/test_concurrency_config.py::test_composition_defaults_the_sub_cap_off": "integration",
    "tests/test_concurrency_config.py::test_composition_wires_the_sub_cap_decorator": "integration",
    "tests/test_config_failfast.py::test_parse_csv_with_whitespace": "unit",
    "tests/test_config_failfast.py::test_parse_empty_returns_empty_list": "unit",
    "tests/test_config_failfast.py::test_parse_non_numeric_raises_value_error": "unit",
    "tests/test_config_failfast.py::test_parse_single_id": "unit",
    "tests/test_config_server_guard.py::test_allow_remote_env_values_enable_the_opt_in": "architecture",
    "tests/test_config_server_guard.py::test_build_prompt_stack_passes_the_allow_remote_flag": "integration",
    "tests/test_config_server_guard.py::test_build_prompt_stack_rejects_non_loopback": "integration",
    "tests/test_config_server_guard.py::test_cli_mode_ignores_the_host_guard": "integration",
    "tests/test_config_server_guard.py::test_importing_config_with_a_non_loopback_host_does_not_fail": "architecture",
    "tests/test_config_server_guard.py::test_other_allow_remote_env_values_disable_the_opt_in": "architecture",
    "tests/test_config_split.py::test_dangling_minimax_aliases_are_gone": "unit",
    "tests/test_config_split.py::test_resolve_opencode_cmd_skips_windows_npm_path_on_posix": "unit",
    "tests/test_config_split.py::test_resolve_opencode_cmd_tolerates_expanduser_failure": "unit",
    "tests/test_core_isolation_boundary.py::test_services_package_imports_no_frontends_or_transport": "static",
    "tests/test_core_strings.py::test_permissions_module_owns_no_ui_notice": "static",
    "tests/test_core_strings.py::test_prompt_service_has_no_ui_copy_literals": "static",
    "tests/test_engine_capacity.py::test_cli_ignores_the_verdict": "integration",
    "tests/test_engine_capacity.py::test_composition_caps_limit_from_verdict": "integration",
    "tests/test_engine_capacity.py::test_write_then_load_round_trips": "integration",
    "tests/test_message_bubble.py::test_normalize_collapses_blank_lines_and_preserves_emojis": "unit",
    "tests/test_mobile_layout.py::test_breakpoints_padding_and_drawer_width": "unit",
    "tests/test_mobile_layout.py::test_layout_constants_and_touch_target": "unit",
    "tests/test_mobile_layout.py::test_layout_module_is_flet_free": "unit",
    "tests/test_mobile_layout.py::test_viewport_from_page_accepts_mapping_edges": "unit",
    "tests/test_mobile_layout.py::test_viewport_from_page_reads_size_and_media_insets": "unit",
    "tests/test_mobile_layout.py::test_viewport_from_page_tolerates_missing_or_partial_fake": "unit",
    "tests/test_source_label.py::test_flet_chat_view_source_label_is_shared_app": "static",
    "tests/test_sidebar_tile.py::test_message_count_label": "unit",
    "tests/test_sidebar_tile.py::test_relative_time_labels": "unit",
    "tests/test_status_strip.py::test_format_uptime": "unit",
    "tests/test_explorer_screen.py::test_screen_source_has_no_controller_dependency": "static",
    "tests/test_flet_data_boundary.py::test_data_package_exists": "static",
    "tests/test_flet_data_boundary.py::test_data_package_has_zero_frontend_imports": "static",
    "tests/test_flet_data_boundary.py::test_main_builds_the_data_controllers": "static",
    "tests/test_flet_data_boundary.py::test_main_does_not_write_the_workdir_at_startup": "static",
    "tests/test_flet_data_controllers.py::test_default_profile_name_constant_is_usable": "unit",
    "tests/test_flet_data_controllers.py::test_explorer_deliberately_skips_the_loadable_mixin": "unit",
    "tests/test_flet_data_controllers.py::test_last_session_name_empty_is_none": "unit",
    "tests/test_flet_data_controllers.py::test_last_session_name_falls_back_to_adopted_name_then_real_id": "unit",
    "tests/test_flet_data_controllers.py::test_last_session_name_ignores_drafts_when_an_engine_exists": "unit",
    "tests/test_flet_data_controllers.py::test_last_session_name_only_drafts_returns_the_first_draft": "unit",
    "tests/test_flet_data_controllers.py::test_last_session_name_picks_the_first_engine_row_in_list_order": "unit",
    "tests/test_flet_data_controllers.py::test_load_controllers_share_the_loadable_mixin": "unit",
    "tests/test_flet_data_controllers.py::test_load_error_carries_a_typed_failure": "unit",
    "tests/test_flet_data_controllers.py::test_sidebar_initial_snapshot_is_idle": "unit",
    "tests/test_flet_data_controllers.py::test_sidebar_snapshot_has_the_expected_fields": "unit",
    "tests/test_flet_data_controllers.py::test_sidebar_snapshot_is_frozen": "unit",
    "tests/test_flet_data_controllers.py::test_sidebar_uses_a_default_profile_name": "unit",
    "tests/test_flet_data_controllers.py::test_toggle_calls_no_service": "unit",
    "tests/test_flet_data_controllers.py::test_toggle_flips_the_cached_snapshot": "unit",
    "tests/test_flet_data_controllers.py::test_toggle_is_synchronous": "unit",
    "tests/test_flet_data_controllers.py::test_toggle_preserves_loaded_data": "unit",
    "tests/test_flet_onboarding.py::test_config_path_resolution_uses_storage_then_dev_fallback": "unit",
    "tests/test_flet_onboarding.py::test_config_store_save_is_atomic_and_load_is_tolerant": "unit",
    "tests/test_flet_onboarding.py::test_detect_runtime_explicit_override_and_storage_fallback": "unit",
    "tests/test_flet_onboarding.py::test_detect_runtime_fails_closed_to_apk_with_storage": "unit",
    "tests/test_flet_onboarding.py::test_resolve_bootstrap_apk_has_no_loopback_default_and_invalid_falls_back_to_onboarding": "unit",
    "tests/test_flet_onboarding.py::test_resolve_bootstrap_preseed_token_without_url_needs_url_only": "unit",
    "tests/test_flet_onboarding.py::test_resolve_bootstrap_url_precedence_explicit_env_stored": "unit",
    "tests/test_flet_onboarding.py::test_resolve_bootstrap_workshop_defaults_to_loopback": "unit",
    "tests/test_flet_onboarding.py::test_validate_base_url_apk_accepts_https_public_and_normalizes": "unit",
    "tests/test_flet_onboarding.py::test_validate_base_url_apk_rejects_invalid_or_insecure": "unit",
    "tests/test_flet_onboarding.py::test_validate_base_url_apk_rejects_loopback_even_over_https": "unit",
    "tests/test_flet_onboarding.py::test_validate_base_url_workshop_allows_http_lan_and_loopback": "unit",
    "tests/test_flet_onboarding.py::test_validation_and_exchange_errors_have_actionable_copy": "unit",
    "tests/test_frontend_gate.py::test_frontend_gate_module_is_ptb_free": "architecture",
    "tests/test_log_format_selection.py::test_make_formatter_json_returns_json_formatter": "unit",
    "tests/test_log_format_selection.py::test_make_formatter_text_returns_keyvalue_formatter": "unit",
    "tests/test_log_format_selection.py::test_make_formatter_unknown_falls_back_to_text": "unit",
    "tests/test_opencode_db.py::test_default_db_path_honors_the_override": "unit",
    "tests/test_opencode_sessions.py::test_catalog_sql_excludes_children_and_unknown_ids": "integration",
    "tests/test_opencode_sessions.py::test_catalog_sql_returns_a_root_session": "integration",
    "tests/test_opencode_sessions.py::test_count_sql_counts_only_root_sessions_of_the_directory": "integration",
    "tests/test_opencode_sessions.py::test_count_sql_is_not_capped": "integration",
    "tests/test_opencode_sessions.py::test_list_sql_respects_the_limit": "integration",
    "tests/test_opencode_sessions.py::test_list_sql_returns_roots_for_the_directory_only": "integration",
    "tests/test_opencode_sessions.py::test_list_sql_uses_forward_slash_directory": "integration",
    "tests/test_opencode_sessions.py::test_messages_sql_before_cursor_can_return_a_single_turn": "integration",
    "tests/test_opencode_sessions.py::test_messages_sql_before_cursor_is_exclusive": "integration",
    "tests/test_opencode_sessions.py::test_messages_sql_excludes_messages_without_text_parts": "integration",
    "tests/test_opencode_sessions.py::test_messages_sql_returns_text_parts_in_ascending_order": "integration",
    "tests/test_opencode_sessions.py::test_messages_sql_returns_the_tail_page": "integration",
    "tests/test_opencode_sessions.py::test_normalized_messages_sql_still_parses_against_sqlite": "integration",
    "tests/test_opencode_sessions.py::test_opencode_sessions_module_is_ptb_free": "architecture",
    "tests/test_resilience.py::test_reconcile_targets_named_session": "integration",
    "tests/test_provision_chat_token.py::test_direct_script_execution_help_imports_repo_modules": "architecture",
    "tests/test_resilience.py::test_reconnect_reconciles_each_session_and_clears_orphans": "integration",
    "tests/test_resilience.py::test_render_history_replaces_a_stale_partial": "component",
    "tests/test_session_buckets.py::test_helper_module_is_flet_free": "architecture",
    "tests/test_session_capture.py::test_first_prompt_bootstraps_default_and_persists_the_id": "integration",
    "tests/test_session_capture.py::test_new_chat_first_prompt_persists_and_second_reuses": "integration",
    "tests/test_session_capture.py::test_session_id_persists_when_the_turn_is_interrupted_after_creation": "integration",
    "tests/test_session_service.py::test_ensure_active_activates_an_existing_default_in_the_real_store": "integration",
    "tests/test_session_service.py::test_ensure_active_creates_default_on_a_fresh_key": "integration",
    "tests/test_session_service.py::test_ensure_active_is_idempotent": "integration",
    "tests/test_session_service.py::test_ensure_active_returns_the_active_session_from_the_real_store": "integration",
    "tests/test_session_service.py::test_prune_keeps_a_bound_draft_without_prompts": "integration",
    "tests/test_session_service.py::test_prune_keeps_a_draft_with_a_prompt": "integration",
    "tests/test_session_service.py::test_prune_keeps_the_active_empty_draft": "integration",
    "tests/test_session_service.py::test_prune_removes_abandoned_empty_drafts": "integration",
    "tests/test_session_service.py::test_rename_survives_a_store_restart": "integration",
    "tests/test_settings_service.py::test_set_model_updates_the_effective_model_read_by_prompts": "integration",
    "tests/test_settings_service.py::test_set_persists_and_get_reflects_it": "integration",
    "tests/test_settings_service.py::test_set_workdir_delegates_to_select": "integration",
    "tests/test_settings_service.py::test_set_workdir_missing_is_rejected": "integration",
    "tests/test_settings_service.py::test_set_workdir_non_git_is_accepted": "integration",
    "tests/test_settings_service.py::test_set_workdir_outside_home_is_rejected": "integration",
    "tests/test_settings_service.py::test_settings_round_trip_through_real_session_store": "integration",
    "tests/test_ui_strings.py::test_strings_module_is_flet_free": "architecture",
    "tests/test_workdir_paths.py::test_resolve_within_accepts_a_symlink_inside_home": "component",
    "tests/test_workdir_paths.py::test_resolve_within_accepts_an_existing_directory": "component",
    "tests/test_workdir_paths.py::test_resolve_within_rejects_a_file": "component",
    "tests/test_workdir_paths.py::test_resolve_within_rejects_a_missing_path": "component",
    "tests/test_workdir_paths.py::test_resolve_within_rejects_a_symlink_escape": "component",
    "tests/test_workdir_paths.py::test_resolve_within_rejects_the_parent_of_home": "component",
    "tests/test_workdir_paths.py::test_resolve_within_rejects_traversal_even_when_missing": "component",
    "tests/test_workdir_service.py::test_env_tokens_only_in_effective_workdir": "static",
}


def path_default(nodeid: str) -> str:
    path = nodeid.split("::", 1)[0]
    if path.startswith("tests/e2e/"):
        return "e2e"
    if path.startswith("tests/integration/"):
        return "integration"
    if path.startswith("tests/api/"):
        return "component"
    return "unit"


def category_for_nodeid(nodeid: str) -> str:
    base = nodeid.split("[", 1)[0]
    if base in OVERRIDES:
        return OVERRIDES[base]
    path = nodeid.split("::", 1)[0]
    return FILE_DEFAULT.get(path, path_default(nodeid))
