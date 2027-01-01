# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The effect tests run as a lane that acts (OMN-20866).

The final check before a write honours the orchestrator contract's mode, whose
shipped defaults send no write.
"""

import pytest

from omnimarket.nodes.node_pr_landing_github_effect.handlers import (
    handler_pr_landing_github as handler_module,
)


@pytest.fixture(autouse=True)
def _acting_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")


@pytest.fixture(autouse=True)
def _new_window_judgment() -> None:
    """Each window test takes its own judgment time, when it first needs one."""
    # Imported here: only the window tests need the road module.
    from tests.unit.nodes.node_pr_landing_github_effect import (
        test_pr_landing_window_road_omn_28609 as road,
    )

    road._JUDGED_AT.clear()


@pytest.fixture(autouse=True)
def _ordinary_merge_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests of the ordinary road run it under the ``ordinary`` merge lane.

    The contract ships ``windowed``; a window test overrides this fixture.
    """
    monkeypatch.setattr(handler_module, "read_merge_lane", lambda: "ordinary")
