"""The lander tests run as a lane that acts (OMN-20866).

The contract's shipped defaults send no write; a test of the shipped defaults
removes these names itself.
"""

from datetime import timedelta

import pytest

from omnimarket.nodes.node_pr_landing_orchestrator.orchestration import (
    reading_interval,
)


@pytest.fixture(autouse=True)
def _acting_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    # The stored time between two readings, as a lane that has set it (OMN-28437).
    monkeypatch.setattr(
        reading_interval,
        "load_reading_interval",
        lambda: timedelta(minutes=2),
    )
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
