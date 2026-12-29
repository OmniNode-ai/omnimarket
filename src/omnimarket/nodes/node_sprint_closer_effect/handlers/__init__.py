# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
from typing import TYPE_CHECKING

from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_claim_decision import (
    _no_duplicate_member as unique_json_members,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_claim_decision import (
    decide_claim,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    HandlerSprintCloserEligibility,
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_decision import (
    SprintCloserDecision,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_requirement_report import (
        HandlerRequirementReport,
    )

__all__ = [
    "HandlerRequirementReport",
    "HandlerSprintCloserEligibility",
    "SprintCloserDecision",
    "decide_claim",
    "decide_eligibility",
    "unique_json_members",
]


def __getattr__(name: str) -> object:
    """Load HandlerRequirementReport on first use (OMN-28564).

    Its readers reach modules that resolve paths at import, and the Temporal
    workflow sandbox runs this package and refuses that.
    """
    if name == "HandlerRequirementReport":
        from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_requirement_report import (
            HandlerRequirementReport,
        )

        return HandlerRequirementReport
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
