# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23413 AC62: the hook-migration-rollback item names the nine rollback cases
among the 17 tests omnimarket#7681 added, so none can drop out of the local Done
gate."""

from __future__ import annotations

from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[2]
_FILE = "tests/e2e/test_setup_claude_hook_component.py"
_CASES = (
    "test_delegation_on_retires_the_earlier_setup_only_for_a_working_onex_hook",
    "test_delegation_on_keeps_the_earlier_setup_when_the_onex_plugin_fails_its_recheck",
    "test_failed_migration_restores_saved_switch_under_shell_override",
    "test_a_rollback_that_cannot_reinstall_the_earlier_plugin_restores_the_rest",
    "test_a_failed_uninstall_keeps_one_copy_of_each_earlier_row",
    "test_a_migration_whose_replacement_fails_its_recheck_keeps_the_earlier_plugin",
    "test_customer_repair_keeps_an_earlier_delegation_the_onex_plugin_cannot_replace",
    "test_customer_hook_component_retires_an_earlier_delegation",
    "test_hook_repair_changes_nothing_when_the_delegation_bit_cannot_turn_on",
)


def _rollback_check() -> str:
    contract = yaml.safe_load((_ROOT / "contracts" / "OMN-23413.yaml").read_text())
    items = [
        item
        for item in contract["dod_evidence"]
        if item["id"] == "dod-omn23413-hook-migration-rollback"
    ]
    assert len(items) == 1, [item["id"] for item in contract["dod_evidence"]]
    checks = items[0]["checks"]
    assert len(checks) == 1, checks
    return str(checks[0]["check_value"])


def test_every_rollback_case_is_bound() -> None:
    command = _rollback_check()
    missing = [case for case in _CASES if f"{_FILE}::{case}" not in command]
    assert missing == [], f"not bound: {missing}"


def test_the_rollback_cases_fail_rather_than_skip() -> None:
    """The flag is the command's environment prefix, so pytest sees it."""
    assert _rollback_check().split()[:2] == ["env", "ONEX_E2E_REQUIRE_COMPLETE=1"]


def test_every_bound_case_exists() -> None:
    source = (_ROOT / _FILE).read_text()
    absent = [case for case in _CASES if f"def {case}(" not in source]
    assert absent == [], absent
