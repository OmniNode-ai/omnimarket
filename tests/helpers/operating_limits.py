# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operating limits a test runs under, and a settings store holding them (OMN-28340).

The live limits are only in the settings store. These are a test's own values, never a fallback for live code.
"""

from __future__ import annotations

from omnimarket.models.model_operating_limits import ModelSprintCloserRunLimits

STACK_LIMITS = {"docker_wait_s": 600, "engine_s": 30}
HOOK_LIMITS = {"timeout_s": 240.0, "grace_s": 30.0}

CLOSER_LIMITS: dict[str, object] = {
    "check_timeout_s": 240,
    "verify_timeout_s": 900,
    "ticket_call_timeout_s": 90,
    "projection_read_timeout_s": 5,
    "batch_width": 4,
    "run_budget_s": 4320,
    "unrun_retry_wait_s": 200,
    "unrun_max_tries": 3,
    "unrun_write_reserve_s": 150,
}
GATE_LIMITS: dict[str, object] = {
    "ticket_read_bound_s": 60,
    "clone_freshness_bound_s": 150,
    "item_bound_s": 300,
}
FILL_POD_LIMITS = {"runner_mib": 260, "reserve_mib": 768, "max_runners": 40}


def limits(**changed: object) -> ModelSprintCloserRunLimits:
    return ModelSprintCloserRunLimits.model_validate({**CLOSER_LIMITS, **changed})


class LimitsStore:
    """A test edits ``records`` to change the operating limits in its store."""

    def __init__(self) -> None:
        self.records: dict[str, object] = {
            "scm_command_limits": {
                "read_s": 60.0,
                "write_s": 60.0,
                "duplicate_check_s": 60.0,
                "git_credential_s": 60.0,
                "git_s": 30,
                "ls_remote_s": 120,
            },
            "ticket_command_limits": {
                "create_s": 60.0,
                "read_s": 60.0,
                "read_batch_s": 120.0,
                "read_first_text_s": 120.0,
                "comment_s": 60.0,
                "transition_s": 570.0,
                "append_criteria_s": 60.0,
                "replace_criterion_s": 60.0,
                "remove_criterion_s": 60.0,
                "search_s": 60.0,
                "list_comments_s": 120.0,
            },
            "mcp_adapter_command_limits": {"timeout_s": 30.0},
            "ci_checkout_command_limits": {"timeout_s": 60.0},
            "work_ledger_command_limits": {
                "append_s": 60.0,
                "runtime_append_s": 60.0,
                "replay_s": 60.0,
                "handoff_wait_s": 30.0,
                "handoff_settle_s": 5.0,
            },
            "pr_state_command_limits": {"request_s": 10.0, "wait_s": 600.0},
            "lab_work_command_limits": {
                "timeout_s": 1800,
                "wait_slack_s": 300,
                "window_s": 22.0,
            },
            "test_loop_command_limits": {
                "timeout_s": 300,
                "wait_slack_s": 900,
                "ready_s": 120.0,
                "shutdown_s": 60.0,
                "delegate_s": 900,
            },
            "clone_refresh_command_limits": {"timeout_s": 600.0},
            "login_command_limits": {"timeout_s": 300.0},
            "tenant_command_limits": {"timeout_s": 30},
            "setup_command_limits": {"timeout_s": 7200},
            "stack_command_limits": dict(STACK_LIMITS),
            "delegation_hook_limits": dict(HOOK_LIMITS),
            "trace_command_limits": {"timeout_s": 10.0},
            "code_edit_command_limits": {
                "delegate_s": 900,
                "git_s": 60,
                "check_s": 300,
            },
            "concord_command_limits": {"timeout_s": 60.0},
            "agent_wake_command_limits": {"timeout_s": 600.0},
            "lane_dispatch_command_limits": {
                "minimum_s": 600,
                "calls_per_item": 3,
                "overhead_s": 60,
            },
            "silent_alarm_command_limits": {"timeout_s": 900},
            "hourly_tick_command_limits": {"timeout_s": 60},
            "patch_dispatch_command_limits": {"timeout_s": 600},
            "registry_units_command_limits": {"timeout_s": 600},
            "architecture_discovery_command_limits": {"timeout_s": 5490},
            "integration_test_command_limits": {"timeout_s": 120},
            "sprint_closer_limits": dict(CLOSER_LIMITS),
            "dod_verify_gate_limits": dict(GATE_LIMITS),
            "fill_pod_limits": dict(FILL_POD_LIMITS),
        }

    async def read_current(self, overlay_id: str) -> dict[str, object] | None:
        document = self.records.get(overlay_id)
        if isinstance(document, Exception):
            raise document
        return None if document is None else {"document": document}
