# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings-change trigger built the way auto-wiring builds it: no arguments (OMN-26652)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from omnimarket.models.overlay_store.model_overlay_setting_audit import (
    ModelOverlaySettingAudit,
)
from omnimarket.nodes.node_delegation_check_regression_effect.handlers.handler_setting_set_trigger import (
    HandlerCheckRegressionOnSettingSet,
)
from omnimarket.nodes.node_delegation_check_regression_effect.models.model_check_regression import (
    EnumCheckRegressionOutcome,
    EnumCheckVerdict,
)

pytestmark = pytest.mark.unit


def _audit(overlay_id: str, path: str) -> ModelOverlaySettingAudit:
    return ModelOverlaySettingAudit(
        overlay_id=overlay_id,
        key="endpoint",
        setting_path=path,
        actor="operator",
        previous_present=True,
        previous_value="host-a:8000",
        new_value="host-b:8000",
        document_digest="0" * 64,
        set_at=datetime(2026, 11, 23, 13, 46, 25, tzinfo=UTC),
    )


def test_a_handler_built_with_no_arguments_handles_one_audit_row() -> None:
    result = HandlerCheckRegressionOnSettingSet().handle(
        _audit("delegation_routing", "local_endpoints/backends/[name=a]/endpoint")
    )
    # The checks come from the node's declared settings (overlay.defaults.yaml).
    assert result.selected_checks == ("C13", "C14", "C29")
    # No live check source exists: every reading is unread, none is invented, and the result says so.
    assert [v.verdict for v in result.verdicts] == [EnumCheckVerdict.UNREAD] * 3
    assert [v.previous for v in result.verdicts] == [None] * 3
    assert result.alarms == ()
    assert result.delivery == ()
    assert result.failure.startswith("no-live-check-source:")


def test_a_row_that_selects_no_check_reports_no_failure() -> None:
    result = HandlerCheckRegressionOnSettingSet().handle(
        _audit("some_other_overlay", "x/y")
    )
    assert result.outcome is EnumCheckRegressionOutcome.NO_CHECKS
    assert result.failure == ""
