# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OMN-26620 setup, CLI and routing tests hold no model id of their own (OMN-26651).

The hard-coded model guard (omnibase_core ``check-hardcoded-model-config-compute``) refuses a
model id in a test like it does in source. A test declares its own fixture ids, or reads the
names it needs from the routing settings. This file scans each listed test with the guard's
own ``scan`` and the packaged policy and fails on any family M finding. No baseline entry is
added: the listed files carry no model id.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

import pytest
from omnibase_core.utils.util_safe_yaml_loader import load_yaml_content_as_model
from omnibase_core.validation.hardcoded_model_config.handler import scan
from omnibase_core.validation.hardcoded_model_config.models import (
    ModelHardcodedModelConfigPolicy,
)

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[2]

# The files the guard reported on dev, found by running it over the whole tree.
_SCOPE = (
    "tests/unit/cli/test_a23_f17_key_refusal_plain_words_omn26620.py",
    "tests/unit/cli/test_a23_lane3_task_failure_marks_model_omn26620.py",
    "tests/unit/cli/test_local_failed_skip_omn26620.py",
    "tests/unit/cli/test_local_recheck_omn26620.py",
    "tests/unit/cli/test_model_removal_undo_omn26620.py",
    "tests/unit/cli/test_models_add_saves_nothing_omn26620.py",
    "tests/unit/cli/test_models_test_each_model_omn26620.py",
    "tests/unit/cli/test_omn21059_default_model_every_provider.py",
    "tests/unit/cli/test_secret_failures_plain_omn26620_a25.py",
    "tests/unit/handlers/routing/test_a23_f6_chat_default_omn26620.py",
    "tests/unit/handlers/routing/test_a23_lane2_defaults_omn26620.py",
    "tests/unit/nodes/node_hook_delegate_effect/test_delegation_hook_command_omn26620.py",
    "tests/unit/nodes/node_llm_delegation_call_effect/test_a23_f7_intent_probe_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/dplus_support.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_f4_keys_layout_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane2_listing_words_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane3_hangup_stops_task_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane4_first_run_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane4_task_failure_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane5_ansi_selection_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_lane5_resume_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_review_fixes_wfixa.py",
    "tests/unit/nodes/node_onex_setup_effect/test_a23_review_fixes_wfixb.py",
    "tests/unit/nodes/node_onex_setup_effect/test_config_key_rows_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_dashboard_ac77_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_dashboard_live_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_delegation_ac76_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_delegation_guard_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_delegation_review_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_delegation_short_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_dplus_resume_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_dplus_review3_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_keys_standard_1205_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_layout_fixes_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_metering_in_dashboard_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_models_order_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_models_verify2_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_models_words_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_one_selection_style_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_onex_tui_debug_drawer.py",
    "tests/unit/nodes/node_onex_setup_effect/test_onex_tui_local_servers.py",
    "tests/unit/nodes/node_onex_setup_effect/test_onex_tui_named_connection_status.py",
    "tests/unit/nodes/node_onex_setup_effect/test_onex_tui.py",
    "tests/unit/nodes/node_onex_setup_effect/test_openrouter_names_routers_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_picker_columns_1205_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_provider_add_window_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_providers_leftovers_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_providers_page_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_status_line_fits.py",
    "tests/unit/nodes/node_onex_setup_effect/test_tabs_model.py",
    "tests/unit/nodes/node_onex_setup_effect/test_tui_pages_1205_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_tui_polish_1205_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_tui_pro_1205_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_welcome_cards_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_welcome_motion_omn26620.py",
    "tests/unit/nodes/node_onex_setup_effect/test_welcome_review_r1_omn26620.py",
)


def _policy() -> ModelHardcodedModelConfigPolicy:
    raw = (
        resources.files("omnibase_core.validation.hardcoded_model_config")
        .joinpath("policy.yaml")
        .read_text(encoding="utf-8")
    )
    return load_yaml_content_as_model(raw, ModelHardcodedModelConfigPolicy)


def test_scope_files_exist() -> None:
    missing = [name for name in _SCOPE if not (_ROOT / name).is_file()]
    assert not missing, missing


def test_scope_files_hold_no_model_id() -> None:
    policy = _policy()
    found: list[str] = []
    for name in _SCOPE:
        text = (_ROOT / name).read_text(encoding="utf-8")
        found.extend(
            f"{name}:{f.line}: {f.matched_text!r}"
            for f in scan(name, text, policy)
            if f.family == "M"
        )
    assert not found, "\n".join(found)


def test_guard_still_sees_a_planted_model_id() -> None:
    """Positive control: the scan reports a model id in a test path."""
    planted = 'MODEL = "' + "gpt-" + '5-nano"\n'
    hits = scan("tests/unit/planted_probe.py", planted, _policy())
    assert [h.family for h in hits] == ["M"]
