"""The lander tests run as a lane that acts (OMN-20866).

The contract's shipped defaults send no write; a test of the shipped defaults
removes these names itself.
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
def _ordinary_merge_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests of the ordinary road run it under the ``ordinary`` merge lane.

    The contract ships ``windowed``; a window test overrides this fixture.
    """
    monkeypatch.setattr(handler_module, "read_merge_lane", lambda: "ordinary")
