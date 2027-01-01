# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A goal judgment is stamped when its test starts, not when a module is imported.

The effect handler refuses a judgment older than the contract's age limit on the
real clock, so an import-time stamp fails every test that a long suite reaches
after that limit.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest

from tests.unit.nodes.node_pr_landing_github_effect import (
    test_pr_landing_window_road_omn_28609 as road,
)
from tests.unit.nodes.node_pr_landing_orchestrator import _builders

pytestmark = pytest.mark.unit

# Taken after both modules above were imported, so their import stamps are older.
_COLLECTED_AT = datetime.fromtimestamp(time.time(), UTC)


def test_the_judgment_of_a_hand_built_command_is_stamped_for_this_test() -> None:
    assert _builders.JUDGED_AT > _COLLECTED_AT


def test_the_window_road_judgment_is_stamped_for_this_test() -> None:
    assert road.JUDGED_AT > _COLLECTED_AT
