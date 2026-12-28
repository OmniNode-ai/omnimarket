# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The last question before a product pull request is merged, armed or enqueued.

The effect reads the workflow row twice with the arm gate between the two reads
(OMN-20866). This module types what each read gave and judges them, pure: no
clock and no read. Both reads are compared with the binding the command carries,
never only with each other.

Order of the refusals when two hold at once, first one named:

1. the row of the second read is missing (``goal_unreadable``);
2. the row carries an uncertain earlier send (``send_uncertain``);
3. the goal rule's own refusal of the newest judgment (held, unknown);
4. a judgment other than the bound one on either read (``goal_replaced``);
5. another row version (``row_moved``);
6. another outstanding command, or a row that no longer owns this one.

So a HELD that arrives while the arm gate runs is ``goal_held``, not ``row_moved``.
Two equal versions prove only that the row did not move between the reads.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from omnimarket.enums.enum_pr_landing_refusal_detail import (
    EnumPrLandingRefusalDetail,
)
from omnimarket.enums.enum_pr_landing_withheld_reason import (
    EnumPrLandingWithheldReason,
)
from omnimarket.models.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingWorkflowRow,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.goal_admission import (
    decide_goal,
)
from omnimarket.nodes.node_pr_landing_orchestrator.orchestration.handler_pr_landing_goal_binding import (
    judgment_identity,
)


def refusal_text(
    reason: EnumPrLandingWithheldReason,
    detail: EnumPrLandingRefusalDetail | None = None,
) -> str:
    """``<reason>`` or ``<reason>: <detail>``, the text a refused write carries."""
    return reason.value if detail is None else f"{reason.value}: {detail.value}"


def unreadable(detail: EnumPrLandingRefusalDetail) -> str:
    return refusal_text(EnumPrLandingWithheldReason.GOAL_UNREADABLE, detail)


def not_authorized(detail: EnumPrLandingRefusalDetail | None = None) -> str:
    return refusal_text(EnumPrLandingWithheldReason.MUTATION_NOT_AUTHORIZED, detail)


@dataclass(frozen=True)
class PendingRead:
    """One read of the row: its key, its version and what it holds."""

    key: str
    version: int
    row: ModelPrLandingWorkflowRow


@dataclass(frozen=True)
class PendingAnswer:
    """The first read of a queued command: a refusal, or what the second is held to.

    ``still_owns`` is the pure ownership rule of the first read, asked again of
    the second. ``read_again`` reads the same key once more. The answer is false
    when it refuses.
    """

    command: ModelPrLandingGithubRequest
    refusal: str | None = None
    first: PendingRead | None = None
    read_again: Callable[[], Awaitable[PendingRead | None]] | None = None
    still_owns: Callable[[ModelPrLandingWorkflowRow], bool] | None = None

    def __bool__(self) -> bool:
        return self.refusal is None


def judge_write(
    command: ModelPrLandingGithubRequest,
    first: PendingRead,
    second: PendingRead | None,
    still_owns: Callable[[ModelPrLandingWorkflowRow], bool],
    *,
    now: datetime,
    max_age: timedelta,
) -> str | None:
    """Why this command may not write as of ``now``, or None."""
    detail = EnumPrLandingRefusalDetail
    binding = command.goal_binding
    if binding is None:
        return not_authorized(detail.BINDING_MISSING)
    if second is None:
        return unreadable(detail.ROW_MISSING)
    flight = second.row.effect_in_flight
    if flight is not None and flight.recovery_uncertain:
        return not_authorized(detail.SEND_UNCERTAIN)
    decision = decide_goal(
        second.row.goal,
        binding.head_sha,
        repository=binding.repository,
        pr_number=binding.pr_number,
        now=now,
        max_age=max_age,
    )
    if decision.withheld is EnumPrLandingWithheldReason.GOAL_UNKNOWN:
        return decision.reason_text
    if decision.withheld is not None:
        # A held reason is the producer's text; only the code leaves this node.
        return refusal_text(decision.withheld)
    for read in (first, second):
        judged = read.row.goal
        if judged is None or judgment_identity(judged) != binding.judgment_id:
            return refusal_text(EnumPrLandingWithheldReason.GOAL_REPLACED)
    if (second.key, second.version) != (first.key, first.version):
        return not_authorized(detail.ROW_MOVED)
    if flight != first.row.effect_in_flight:
        return not_authorized(detail.PENDING_IDENTITY_CHANGED)
    if not still_owns(second.row):
        return not_authorized()
    return None


__all__: list[str] = [
    "PendingAnswer",
    "PendingRead",
    "judge_write",
    "not_authorized",
    "refusal_text",
    "unreadable",
]
