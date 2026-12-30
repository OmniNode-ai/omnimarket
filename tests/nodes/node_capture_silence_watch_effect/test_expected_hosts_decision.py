# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The function against its hand-written checks, under permuted hosts, aliases and rows (OMN-28247)."""

from __future__ import annotations

import importlib
from typing import Any

import pytest
from pydantic import ValidationError

from tests.nodes.node_capture_silence_watch_effect.decision_checks import (
    CHECKS,
    run_check,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("check", CHECKS, ids=lambda check: check.cid)
def test_judge_expected_hosts(check: Any) -> None:
    function_module = importlib.import_module(
        "omnimarket.nodes.node_capture_silence_watch_effect.handlers.handler_capture_silence_watch"
    )
    run_check(check, function_module.judge_expected_hosts)


def test_a_body_with_plain_state_strings_is_refused_by_the_finding_model() -> None:
    models = importlib.import_module(
        "omnimarket.nodes.node_capture_silence_watch_effect.models"
    )
    state = models.EnumCaptureWatchState.FRESH

    def body(value: object) -> Any:
        return models.ModelHostFinding(
            host="harbor-finch",
            state=value,
            newest_at=None,
            age_seconds=None,
            expected=True,
        )

    with pytest.raises(ValidationError, match="instance of EnumCaptureWatchState"):
        body("FRESH")
    assert body(state).state is state
