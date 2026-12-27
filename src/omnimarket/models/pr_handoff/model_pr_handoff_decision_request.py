# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Input of node_pr_handoff_decision_compute (OMN-20636)."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from omnimarket.events.pr_state import ModelPrStateEmitRequest
from omnimarket.models.pr_handoff.model_pr_handoff_landing_scope import (
    ModelPrHandoffLandingScopeOverlay,
)
from omnimarket.models.pr_handoff.model_pr_handoff_requested import (
    ModelPrHandoffRequested,
)
from omnimarket.models.pr_handoff.model_pr_handoff_review_status import (
    ModelPrHandoffReviewStatus,
)


class ModelPrHandoffDecisionRequest(BaseModel):
    """One request, the newest live observation of its PR, live holds, and the time.

    ``observation`` is the PR watcher's newest ``pr.state.observed`` for the PR
    (None when the watcher has not seen it). ``ledger_holds`` are the ids of the
    live ledger HOLD rows that name the PR or the requesting lane. ``now`` is
    the evaluating message's time: the compute reads no clock.
    ``landing_scope`` is the landing controller's repository scope, as the caller
    read it from its ``landing_scope`` overlay. None means the scope was not
    supplied and the request is refused scope-unread; a record that excludes
    nothing is a valid scope. ``landing_scope_problem`` explains why the caller
    could not read the overlay. The model carries no repository name. ``review_status`` is the fable-review-gate commit statuses the caller read for the PR: absent, the
    handoff is decided as before; present with new_work true, the live head needs a success status or the handoff
    is refused review_status_missing, review_status_failing or review_status_other_head.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    request: ModelPrHandoffRequested
    observation: ModelPrStateEmitRequest | None = None
    ledger_holds: tuple[str, ...] = Field(default=())
    landing_scope: ModelPrHandoffLandingScopeOverlay | None = None
    landing_scope_problem: str | None = None
    review_status: ModelPrHandoffReviewStatus | None = None
    now: Annotated[datetime, AwareDatetime]


__all__: list[str] = ["ModelPrHandoffDecisionRequest"]
