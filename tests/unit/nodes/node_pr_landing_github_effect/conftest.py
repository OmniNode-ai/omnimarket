# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The effect tests run as a lane that acts (OMN-20866).

The final check before a write honours the orchestrator contract's mode, whose
shipped defaults send no write.
"""

import time
from datetime import UTC, datetime

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)
from tests.unit.nodes.node_pr_landing_github_effect import (
    test_pr_landing_window_road_omn_28609 as road,
)
from tests.unit.nodes.node_pr_landing_orchestrator._builders import judged_now


@pytest.fixture(autouse=True)
def _acting_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")


@pytest.fixture(autouse=True)
def _ordinary_merge_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests of the ordinary road run it under the ``ordinary`` merge lane.

    The contract ships ``windowed``; a window test overrides this fixture.
    """
    monkeypatch.setattr(handler_module, "read_merge_lane", lambda: "ordinary")


@pytest.fixture(autouse=True)
def _judgment_made_now(monkeypatch: pytest.MonkeyPatch) -> None:
    """The handler judges a goal's age on the real clock; stamp it for this test."""
    judged_now(monkeypatch)
    monkeypatch.setattr(road, "JUDGED_AT", datetime.fromtimestamp(time.time(), UTC))
