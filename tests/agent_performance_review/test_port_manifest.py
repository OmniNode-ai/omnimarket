# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""Verify the temporary native test inventory against the original test functions."""

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

# Test identifiers at 91f244d and the number of distinct assertion groups to account for.
_SOURCE_GROUP_COUNTS = {
    "tests/test_codex_capture.py::test_clear_reuse_records_safe_gap_and_hook_stdout_stays_empty": 1,
    "tests/test_codex_capture.py::test_concurrent_processes_share_private_salt_and_write_events": 1,
    "tests/test_codex_capture.py::test_existing_v2_store_upgrades_without_changing_manual_job": 1,
    "tests/test_codex_capture.py::test_interleaved_sessions_are_private_and_resume_stable": 1,
    "tests/test_codex_capture.py::test_late_start_creates_partial_binding_and_review_tools_are_excluded": 1,
    "tests/test_codex_capture.py::test_missing_native_session_id_writes_only_sanitized_diagnostic": 1,
    "tests/test_codex_capture.py::test_post_rating_gap_is_labeled_and_frozen_gap_watermark_stays_unchanged": 1,
    "tests/test_codex_capture.py::test_restart_clear_and_fork_continuity_policy": 1,
    "tests/test_codex_capture.py::test_resume_lifecycle_marker_dedupes_and_exposes_occurrence_gap": 1,
    "tests/test_codex_capture.py::test_runtime_gap_invalidates_pending_card_revision": 1,
    "tests/test_codex_capture.py::test_stale_card_rejected_and_saved_runtime_watermark_is_frozen": 1,
    "tests/test_codex_capture.py::test_unattributed_tool_replay_and_stop_without_start_are_gaps": 1,
    "tests/test_codex_context.py::test_cli_persists_only_metadata_and_idempotent_turn": 1,
    "tests/test_codex_context.py::test_cli_requires_both_opt_ins_before_opening_store": 1,
    "tests/test_codex_context.py::test_failed_truncated_malformed_and_unknown_events_are_sanitized": 1,
    "tests/test_codex_context.py::test_no_claim_for_ambiguous_failed_unselected_or_modified_read": 1,
    "tests/test_codex_context.py::test_public_doc_path_and_literal_are_eligible_but_api_key_is_rejected": 1,
    "tests/test_codex_context.py::test_reject_cross_turn_or_cross_root_attribution": 1,
    "tests/test_codex_context.py::test_reject_unsupported_inaccessible_and_sensitive_paths": 1,
    "tests/test_codex_context.py::test_require_identity_and_report_unfinished_command": 1,
    "tests/test_codex_context.py::test_session_hint_for_explicit_resume_is_separate_from_receipt": 1,
    "tests/test_codex_context.py::test_snapshot_and_hash_match_shell_quoted_command": 1,
    "tests/test_codex_context.py::test_stream_fingerprint_includes_discarded_bytes_and_is_task_specific": 1,
    "tests/test_context_inspection.py::test_frozen_rating_and_sharing_exclude_inspector_payloads": 2,
    "tests/test_context_inspection.py::test_no_agent_or_import_can_write_receipts": 1,
    "tests/test_context_inspection.py::test_require_one_inventory_matching_reads_and_one_session": 1,
    "tests/test_desktop_resources.py::test_selected_turn_is_complete_scoped_and_frozen_at_review": 1,
    "tests/test_final_repair.py::test_all_redirects_refused_even_loopback": 1,
    "tests/test_final_repair.py::test_backup_sidecar_symlink_refused": 1,
    "tests/test_final_repair.py::test_base_url_accepts_exact_loopback_only": 1,
    "tests/test_final_repair.py::test_chmod_failure_surfaces_store_error": 1,
    "tests/test_final_repair.py::test_close_after_proof_never_reconnects": 1,
    "tests/test_final_repair.py::test_concurrent_cold_loaders_agree_on_one_config": 1,
    "tests/test_final_repair.py::test_every_private_call_reproves_identity": 1,
    "tests/test_final_repair.py::test_existing_lock_enforced_to_0600": 1,
    "tests/test_final_repair.py::test_fake_ok_without_proof_sees_no_bearer_or_body": 1,
    "tests/test_final_repair.py::test_forged_proof_rejected_without_secret": 1,
    "tests/test_final_repair.py::test_http_call_rejects_non_loopback_before_network": 1,
    "tests/test_final_repair.py::test_http_call_sends_bearer_only_to_intended_target": 1,
    "tests/test_final_repair.py::test_injected_mid_import_error_rolls_back_first_insert": 1,
    "tests/test_final_repair.py::test_load_existing_config_never_creates": 1,
    "tests/test_final_repair.py::test_opener_has_no_following_redirect_handler": 1,
    "tests/test_final_repair.py::test_opener_ignores_environment_proxies": 1,
    "tests/test_final_repair.py::test_oversized_identity_proof_sends_no_secret": 1,
    "tests/test_final_repair.py::test_private_transport_disables_automatic_reconnection": 1,
    "tests/test_final_repair.py::test_secure_file_chmod_failure_surfaces": 1,
    "tests/test_final_repair.py::test_set_busy_locks_all_editable_controls": 1,
    "tests/test_final_repair.py::test_socket_swap_after_proof_never_sends_secret": 1,
    "tests/test_final_repair.py::test_spawned_child_fails_closed_without_preinitialized_config": 1,
    "tests/test_final_repair.py::test_status_on_fresh_dir_creates_nothing": 1,
    "tests/test_final_repair.py::test_stop_on_fresh_dir_creates_nothing": 1,
    "tests/test_final_repair.py::test_symlinked_db_refused_before_sqlite_open": 1,
    "tests/test_final_repair.py::test_symlinked_lock_refused": 1,
    "tests/test_final_repair.py::test_symlinked_wal_refused_before_sqlite_open": 1,
    "tests/test_final_repair.py::test_tmp_alias_parent_still_opens": 1,
    "tests/test_opus_review_fixes.py::test_ascii_auth_still_compared_constant_time": 1,
    "tests/test_opus_review_fixes.py::test_concurrent_cold_opens_converge_without_duplicates": 1,
    "tests/test_opus_review_fixes.py::test_concurrent_domain_conflict_aborts_cleanly_never_raw": 1,
    "tests/test_opus_review_fixes.py::test_injected_migration_failure_rolls_back_and_retry_succeeds": 1,
    "tests/test_opus_review_fixes.py::test_invalid_job_type_rejected_before_query": 1,
    "tests/test_opus_review_fixes.py::test_non_ascii_authorization_is_401_false": 1,
    "tests/test_opus_review_fixes.py::test_non_ascii_proof_is_connection_error_without_secret": 1,
    "tests/test_opus_review_fixes.py::test_other_process_close_preserves_live_wal_and_later_save": 1,
    "tests/test_opus_review_fixes.py::test_repeated_concurrent_cold_open_close_converges": 1,
    "tests/test_opus_review_fixes.py::test_sqlite_locks_survive_second_same_process_store": 1,
    "tests/test_opus_review_fixes.py::test_summary_endpoint_returns_400_for_invalid_filter": 1,
    "tests/test_opus_review_fixes.py::test_two_connection_race_never_leaks_integrity_error": 1,
    "tests/test_regressions.py::test_backup_exclusive_creation": 1,
    "tests/test_regressions.py::test_backup_snapshot_readable_during_wal_use": 1,
    "tests/test_regressions.py::test_browser_payload_requires_explicit_revision": 2,
    "tests/test_regressions.py::test_busy_and_submit_respect_terminal_lock": 1,
    "tests/test_regressions.py::test_busy_hides_retry_and_retry_never_unlocks": 1,
    "tests/test_regressions.py::test_conflict_saved_path_keeps_readonly_confirmation": 1,
    "tests/test_regressions.py::test_conflict_with_pending_job_aborts": 1,
    "tests/test_regressions.py::test_conflict_with_saved_job_aborts_repeat_import_idempotent": 1,
    "tests/test_regressions.py::test_conflicting_rows_in_one_input_abort": 1,
    "tests/test_regressions.py::test_handshake_disables_auto_open_and_bounds_proof_read": 1,
    "tests/test_regressions.py::test_http_exception_maps_to_connection_error": 1,
    "tests/test_regressions.py::test_identical_duplicate_rows_in_one_input_ok": 1,
    "tests/test_regressions.py::test_malformed_config_raises_recovery_error_without_rewrite": 1,
    "tests/test_regressions.py::test_oversized_proof_rejected_before_secret_leaves": 2,
    "tests/test_regressions.py::test_public_card_shows_frozen_snapshot_when_saved": 1,
    "tests/test_regressions.py::test_request_job_after_save_keeps_frozen_snapshot": 1,
    "tests/test_regressions.py::test_saved_state_hides_unsaved_selections": 1,
    "tests/test_regressions.py::test_scope_local_record_imports_with_provenance": 1,
    "tests/test_regressions.py::test_stale_pid_never_kills_unrelated_process": 1,
    "tests/test_regressions.py::test_symlinked_sensitive_paths_refused": 2,
    "tests/test_regressions.py::test_terminal_lock_state_set_by_lock_form": 1,
    "tests/test_regressions.py::test_unknown_scope_rejected": 1,
    "tests/test_regressions.py::test_validate_revision_rejects_bool_and_malformed": 1,
    "tests/test_schema.py::test_bool_rating_rejected": 1,
    "tests/test_schema.py::test_bool_value_rejected": 2,
    "tests/test_schema.py::test_direct_review_rejects_browser_only_revision": 2,
    "tests/test_schema.py::test_exact_skip_ok": 1,
    "tests/test_schema.py::test_gap_reasons_require_no_completion": 1,
    "tests/test_schema.py::test_infinity_rejected": 1,
    "tests/test_schema.py::test_nan_rejected": 1,
    "tests/test_schema.py::test_nonfinite_number_rejected": 1,
    "tests/test_schema.py::test_numeric_skip_rejected": 1,
    "tests/test_schema.py::test_skip_with_extras_rejected": 1,
    "tests/test_schema.py::test_unknown_field_rejected": 1,
    "tests/test_schema.py::test_valid_context_passes": 1,
    "tests/test_schema.py::test_valid_full_passes": 2,
    "tests/test_service.py::test_browser_endpoint_rejects_bad_bodies_and_origin": 2,
    "tests/test_service.py::test_browser_save_requires_revision": 1,
    "tests/test_service.py::test_button_texts_and_no_autocapture": 2,
    "tests/test_service.py::test_close_after_valid_proof_sends_no_secret_or_reconnect": 1,
    "tests/test_service.py::test_concurrent_starters_yield_one_service": 1,
    "tests/test_service.py::test_direct_serve_and_start_agree_on_one_port": 1,
    "tests/test_service.py::test_environment_proxy_receives_no_private_traffic": 1,
    "tests/test_service.py::test_health_status_hygiene_and_file_modes": 3,
    "tests/test_service.py::test_internal_auth_and_origin_host_checks": 3,
    "tests/test_service.py::test_occupied_persisted_port_fails_without_changing_config": 1,
    "tests/test_service.py::test_private_endpoint_rejects_bad_bodies": 2,
    "tests/test_service.py::test_redirect_target_receives_no_bearer_or_content": 1,
    "tests/test_service.py::test_repeated_mcp_processes_preserve_same_url": 1,
    "tests/test_service.py::test_same_url_across_requests_and_restart": 2,
    "tests/test_service.py::test_saved_card_shows_frozen_snapshot_over_http": 2,
    "tests/test_service.py::test_skill_rating_link_and_no_expiry_claim": 1,
    "tests/test_service.py::test_skip_semantics_and_invalid_skip": 3,
    "tests/test_service.py::test_squatter_returning_ok_sees_no_bearer_or_body": 1,
    "tests/test_service.py::test_stdio_bridge_same_url_and_survives_mcp_exit": 3,
    "tests/test_service.py::test_task_api_review_share_and_setup_round_trip": 8,
    "tests/test_service.py::test_transactional_and_stale_and_concurrent_saves": 4,
    "tests/test_smoke_script.py::test_final_stop_failure_reports_failure_and_retains_data": 1,
    "tests/test_smoke_script.py::test_final_stop_success_passes_and_removes_data": 1,
    "tests/test_store.py::test_conflicting_retry_aborts_without_overwrite": 1,
    "tests/test_store.py::test_dry_run_writes_nothing": 1,
    "tests/test_store.py::test_identical_retry_returns_same_receipt": 1,
    "tests/test_store.py::test_import_atomic_idempotent_with_provenance": 1,
    "tests/test_store.py::test_import_conflict_and_malformed_abort_without_partial_writes": 1,
    "tests/test_store.py::test_migrations_tracked_and_rerunnable": 1,
    "tests/test_store.py::test_private_file_modes": 1,
    "tests/test_store.py::test_same_token_stable_and_snapshot_refreshes": 1,
    "tests/test_store.py::test_saved_snapshot_frozen_after_refresh": 1,
    "tests/test_store.py::test_stale_revision_rejected": 1,
    "tests/test_task_scenarios.py::test_agent_finish_stays_awaiting_human_review_until_explicit_review": 1,
    "tests/test_task_scenarios.py::test_delegated_child_measurements_are_not_added_to_parent": 2,
    "tests/test_task_scenarios.py::test_distinct_jobs_in_one_conversation_remain_isolated_when_interleaved": 2,
    "tests/test_task_scenarios.py::test_one_long_automation_is_one_task_with_one_human_review": 2,
    "tests/test_task_scenarios.py::test_share_withholds_bare_temp_paths_but_preserves_urls_and_local_evidence": 1,
    "tests/test_task_scenarios.py::test_success_ratings_do_not_erase_distinct_measured_costs": 2,
    "tests/test_tasks.py::test_ambiguous_legacy_finish_shaped_ids_fail_closed_without_mutation": 1,
    "tests/test_tasks.py::test_baseline_source_is_explicit_and_validated": 1,
    "tests/test_tasks.py::test_browser_route_decodes_legacy_task_id_segments": 1,
    "tests/test_tasks.py::test_community_secret_values_rejected_on_new_writes": 2,
    "tests/test_tasks.py::test_credentials_rejected_without_transcript_scanning": 1,
    "tests/test_tasks.py::test_finish_and_append_reject_identical_cross_operation_ids_after_restart": 1,
    "tests/test_tasks.py::test_finish_replay_is_exact_and_cannot_rewind_a_later_finish": 2,
    "tests/test_tasks.py::test_finish_retries_preserve_frozen_review_and_post_review_evidence": 2,
    "tests/test_tasks.py::test_get_setup_mcp_tool_reads_saved_preferences": 1,
    "tests/test_tasks.py::test_idempotent_event_rejects_payload_changes_and_does_not_duplicate": 1,
    "tests/test_tasks.py::test_imported_legacy_secret_values_are_sanitized": 1,
    "tests/test_tasks.py::test_invalid_task_ids_and_status_filters_raise_validation_errors": 2,
    "tests/test_tasks.py::test_legacy_append_finish_collision_is_rejected_without_modifying_record": 1,
    "tests/test_tasks.py::test_legacy_review_is_backfilled_without_baseline_claim": 1,
    "tests/test_tasks.py::test_list_tasks_returns_private_safe_summaries_while_get_task_is_full": 1,
    "tests/test_tasks.py::test_parent_link_and_criteria_revisions_are_explicit": 2,
    "tests/test_tasks.py::test_resource_provenance_and_metric_validation": 1,
    "tests/test_tasks.py::test_share_drops_account_and_runtime_auth_identifiers": 1,
    "tests/test_tasks.py::test_share_filter_matches_community_private_key_policy": 1,
    "tests/test_tasks.py::test_share_preview_created_at_is_frozen_across_restart": 1,
    "tests/test_tasks.py::test_share_preview_is_frozen_and_contains_only_selected_fields": 3,
    "tests/test_tasks.py::test_share_projects_and_redacts_array_paths_and_includes_context_evidence_and_result": 1,
    "tests/test_tasks.py::test_share_withholds_file_uris_and_punctuation_delimited_local_paths": 1,
    "tests/test_tasks.py::test_stale_review_has_distinct_conflict_error": 1,
    "tests/test_tasks.py::test_task_lifecycle_preserves_missing_ratings_and_requires_human_review": 2,
}

_TARGET_DIRECTORIES = {
    "models": {"tests/models/agent_performance_review"},
    "store": {"tests/nodes/node_agent_performance_review_store_effect"},
    "form_page": {"tests/nodes/node_agent_performance_review_form_effect"},
    "form_lifecycle": {"tests/nodes/node_agent_performance_review_form_effect"},
    "orchestrators": {
        "tests/nodes/node_agent_performance_review_start_orchestrator",
        "tests/nodes/node_agent_performance_review_finish_orchestrator",
    },
    "connection": {"tests/agent_performance_review"},
    "skill": {"tests/agent_performance_review"},
}
_DEFERRED_OR_DROPPED = {"deferred-second-version", "deferred-level-2", "dropped"}


@pytest.mark.unit
def test_manifest_inventory() -> None:
    manifest = yaml.safe_load(
        Path(__file__).with_name("port_manifest.yaml").read_text(encoding="utf-8")
    )
    assert manifest["source_commit"] == "91f244da2c151cccd0a68200cea32a4d5fd91388"
    rows = manifest["source_tests"]
    sources = [row["source"] for row in rows]
    assert len(sources) == len(set(sources)), "duplicate source test"
    assert set(sources) == _SOURCE_GROUP_COUNTS.keys()

    for row in rows:
        source = row["source"]
        primary = {
            k: v for k, v in row.items() if k not in {"source", "additional_groups"}
        }
        groups = [primary, *row.get("additional_groups", [])]
        assert len(groups) == _SOURCE_GROUP_COUNTS[source], source
        descriptions = [group["behavior"] for group in groups]
        assert len(set(descriptions)) == len(groups), source
        for group in groups:
            assert group["behavior"].strip(), source
            if group["status"] == "ported":
                assert group.keys() == {"behavior", "status", "task", "target"}, source
                directory, _, test = group["target"].rpartition("/")
                assert directory in _TARGET_DIRECTORIES[group["task"]], source
                assert re.fullmatch(r"test_[a-z0-9_]+\.py::test_[a-z0-9_]+", test), (
                    source
                )
            else:
                assert group["status"] in _DEFERRED_OR_DROPPED, source
                assert group.keys() == {"behavior", "status", "reason"}, source
                assert group["reason"].strip(), source


@pytest.mark.unit
@pytest.mark.parametrize("task", ["models"])
def test_ported_targets_are_collected_unit_tests(task: str) -> None:
    manifest = yaml.safe_load(
        Path(__file__).with_name("port_manifest.yaml").read_text(encoding="utf-8")
    )
    targets = {
        group["target"]
        for row in manifest["source_tests"]
        for group in [row, *row.get("additional_groups", [])]
        if group["status"] == "ported" and group["task"] == task
    }
    assert targets, f"No tests recorded for {task}"
    files = sorted({target.partition("::")[0] for target in targets})
    root = Path(__file__).resolve().parents[2]
    collection = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-m", "unit", *files],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert collection.returncode == 0, collection.stdout + collection.stderr
    collected = {
        line.partition("[")[0]
        for line in collection.stdout.splitlines()
        if "::" in line
    }
    assert targets <= collected, sorted(targets - collected)
