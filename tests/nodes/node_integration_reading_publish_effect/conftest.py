# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The publish door reads the open CLAIMs for an owner it does not know (OMN-27837); no test here reads a ledger."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_integration_reading_publish_effect import (
    runtime_integration_reading_publish as runtime,
)
from tests.nodes.node_integration_projection_compute.test_integration_projection import (
    BATCH,
)


@pytest.fixture(autouse=True)
def _injected_open_claims(monkeypatch: pytest.MonkeyPatch) -> None:
    """The golden batch's owners count as lanes with an open CLAIM."""
    lanes = frozenset(r["owner"] for r in BATCH["readings"] if r.get("owner"))
    monkeypatch.setattr(runtime, "load_open_claim_lanes", lambda *_a: lanes)
