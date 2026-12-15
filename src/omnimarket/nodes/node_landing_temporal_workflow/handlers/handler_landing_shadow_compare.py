# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shadow decision for one tick against the live decide function. It acts on nothing.

handle(ModelLandingShadowTickRequest) -> ModelLandingShadowTickAnswer. The shadow side decides the way the bus tick
node does (its decider, with the overlay's fair-share setting). The live side is the landing controller's own decide
function run on the same snapshot, unless the tick carries the controller's recorded actions, which are then compared
as they stand.
"""

from __future__ import annotations

from collections.abc import Iterable

from omnimarket.models.landing_decision import ModelLandingAction, ModelLandingFacts
from omnimarket.nodes.node_landing_temporal_workflow.models.model_landing_shadow import (
    LIVE_RECOMPUTED,
    LIVE_RECORDED,
    ModelLandingShadowTickAnswer,
    ModelLandingShadowTickRequest,
    build_report,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_tick_orchestrator.handlers.tick_ports import (
    NodePathDecider,
)


def _keys(actions: Iterable[ModelLandingAction]) -> tuple[str, ...]:
    return tuple(f"{a.kind.value}:{a.subject}" for a in actions)


class HandlerLandingShadowCompare:
    """Pure: one snapshot in, the shadow and live decisions and their difference out."""

    def handle(
        self, request: ModelLandingShadowTickRequest
    ) -> ModelLandingShadowTickAnswer:
        facts = ModelLandingFacts.model_validate_json(request.facts_json)
        shadow = _keys(NodePathDecider().decide(facts, request.fair_share).actions)
        if request.live_actions is None:
            live = _keys(decide_landing(facts).actions)
            source = LIVE_RECOMPUTED
        else:
            live = request.live_actions
            source = LIVE_RECORDED
        return ModelLandingShadowTickAnswer(
            tick=request.tick,
            match=shadow == live,
            shadow_actions=shadow,
            live_actions=live,
            only_shadow=tuple(a for a in shadow if a not in live),
            only_live=tuple(a for a in live if a not in shadow),
            live_source=source,
        )


__all__ = ["HandlerLandingShadowCompare", "build_report"]
