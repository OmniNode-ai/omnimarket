# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-23885: time is kept back only for rungs the router would offer this prompt.

The recorded case: a long code prompt timed out on the first local server while the run
held 135 s of its 240 s for three later rungs, and no later rung existed for it
(``transition=terminate:ladder_exhausted``). The task class still lists several tiers;
the router offers only the local one, so the local attempt may use the whole budget.
"""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from tests.unit.delegation.test_omn17427_rung_budget_keeps_time_for_next_rung import (
    _BACKEND,
    _RUN_BUDGET_SECONDS,
    _install_ladder,
    _run,
)

pytestmark = pytest.mark.unit


def test_no_time_is_kept_for_a_rung_the_router_would_not_offer(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install_ladder(monkeypatch, free_local=False)
    monkeypatch.setattr(port_mod, "next_eligible_tier", lambda *_a, **_k: None)
    monkeypatch.setattr(
        port_mod, "backend_id_for_tier", lambda t, *_a, **_k: _BACKEND.get(t)
    )
    monkeypatch.setattr(
        port_mod,
        "resolve_task_class_tier_order",
        lambda _t: ("local", "cheap_cloud", "cheap_frontier", "claude"),
    )
    monkeypatch.setattr(
        port_mod, "resolve_task_class_rung_floor_seconds", lambda _t: 45
    )

    _, _, calls = _run(monkeypatch, tmp_path, local_behaviour="hang")

    # Three floors held for absent rungs would cut the first call to under 105 s.
    assert calls[0][1] > _RUN_BUDGET_SECONDS - 2 * 45, calls
