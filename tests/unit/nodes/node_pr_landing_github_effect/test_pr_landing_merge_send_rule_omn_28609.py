# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one decision: may a governed operation go out now (OMN-28609)."""

from __future__ import annotations

import pytest

from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation as Op,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
)
from omnimarket.nodes.node_pr_landing_github_effect.handlers.merge_send_rule import (
    merge_send_refusal,
)

ON = ModelPrLandingWindowSetting(active=True, store_connect_timeout_seconds=5)
OFF = ModelPrLandingWindowSetting(active=False, store_connect_timeout_seconds=5)
GOVERNED = (Op.ARM_AUTO_MERGE, Op.ENQUEUE)
OUTSIDE = "write_outside_window"
UNREADABLE = "setting_unreadable"
STRICT_WORDS = ("windowed", None, "", "Ordinary", "ORDINARY", "other")

# (window_number, setting, setting_unreadable) -> reason
STRICT_CASES = [
    (None, None, False, OUTSIDE),
    (None, OFF, False, OUTSIDE),
    (None, ON, False, OUTSIDE),
    (None, None, True, UNREADABLE),
    (1, None, True, UNREADABLE),
    (1, None, False, OUTSIDE),
    (1, OFF, False, OUTSIDE),
    (1, ON, False, None),
]
ORDINARY_CASES = [
    (None, None, False, None),
    (None, OFF, False, None),
    (None, ON, False, OUTSIDE),
    (None, None, True, UNREADABLE),
    (1, None, True, UNREADABLE),
    (1, None, False, OUTSIDE),
    (1, OFF, False, OUTSIDE),
    (1, ON, False, None),
]


def reason_of(value: object) -> str | None:
    return None if value is None else str(value)


@pytest.mark.parametrize("operation", GOVERNED)
@pytest.mark.parametrize("lane", STRICT_WORDS)
@pytest.mark.parametrize(("number", "setting", "unreadable", "expected"), STRICT_CASES)
def test_window_refuses_every_other_mutation_rule_windowed(
    lane: str | None,
    operation: Op,
    number: int | None,
    setting: ModelPrLandingWindowSetting | None,
    unreadable: bool,
    expected: str | None,
) -> None:
    found = merge_send_refusal(lane, operation, number, setting, unreadable)
    assert reason_of(found) == expected


@pytest.mark.parametrize("operation", GOVERNED)
@pytest.mark.parametrize(
    ("number", "setting", "unreadable", "expected"), ORDINARY_CASES
)
def test_window_refuses_every_other_mutation_rule_ordinary(
    operation: Op,
    number: int | None,
    setting: ModelPrLandingWindowSetting | None,
    unreadable: bool,
    expected: str | None,
) -> None:
    found = merge_send_refusal("ordinary", operation, number, setting, unreadable)
    assert reason_of(found) == expected


@pytest.mark.parametrize("operation", [op for op in Op if op not in GOVERNED])
@pytest.mark.parametrize("lane", ["windowed", "ordinary"])
def test_window_refuses_every_other_mutation_rule_ungoverned(
    lane: str, operation: Op
) -> None:
    for number, setting, unreadable, _ in STRICT_CASES:
        assert merge_send_refusal(lane, operation, number, setting, unreadable) is None
