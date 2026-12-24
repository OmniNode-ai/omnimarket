# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door reads the lane queue plan reads the umbrella ticket set from its one setting; these tests set it in the environment."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ONEX_UMBRELLA_TICKETS", "OMN-17427,OMN-19998,OMN-20655,OMN-22478"
    )
