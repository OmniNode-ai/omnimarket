# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A moved upstream stays released until a worker goes (OMN-26208, OMN-27211).

The open-blocker gate holds a worker while a blocker pull request reads open. The upstream a worker
waited on stops counting once it moves, including after a tick that could send no worker.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute import decide_landing
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingBlockerRef,
    ModelLandingFacts,
)

from .test_upstream_open_hold_omn26208 import (
    HEAD_1,
    HELD,
    START,
    UPSTREAM_REF,
    _ended_upstream_open,
    _pr,
    _tick,
    _workers,
)

pytestmark = pytest.mark.unit


def test_a_tick_that_sends_no_worker_keeps_the_moved_upstream_released() -> None:
    state, _ = _ended_upstream_open(HELD)
    held = _pr(
        HELD,
        HEAD_1,
        blocker_refs=(
            ModelLandingBlockerRef(ref=UPSTREAM_REF, state="OPEN", head_sha="4" * 40),
        ),
    )
    loaded = decide_landing(
        ModelLandingFacts(
            tick=3,
            observed_at=START + timedelta(minutes=15),
            state=state,
            prs=(held,),
            load1=10_000.0,
        )
    )
    assert _workers(loaded) == []
    assert _workers(_tick(4, loaded.next_state, (held,))) == [HELD]
