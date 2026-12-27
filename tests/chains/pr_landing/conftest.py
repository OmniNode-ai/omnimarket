"""The lander tests run as a lane that acts (OMN-20866).

The contract's shipped defaults send no write; a test of the shipped defaults
removes these names itself.
"""

import pytest


@pytest.fixture(autouse=True)
def _acting_lane(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_PR_LANDING_GITHUB_MODE", "enforce")
    monkeypatch.setenv("ONEX_PR_LANDING_ARM_ACTION_MODE", "enforce")
