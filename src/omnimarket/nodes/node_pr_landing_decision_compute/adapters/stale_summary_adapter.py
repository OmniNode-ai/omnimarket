# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing decision's seam to the triage node's ``classify_stale_summary`` (OMN-20497).

The rule stays in ``node_pr_lifecycle_triage_compute``; this adapter hands it a red head's
check-run rows in process and returns its verdict.
"""

from __future__ import annotations

from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingPrFacts,
)
from omnimarket.nodes.node_pr_lifecycle_triage_compute.handlers.handler_classify_stale_summary import (
    stale_summary_of,
)


def classify_stale_summary(p: ModelLandingPrFacts) -> str | None:
    """``rerun``, ``refresh``, ``refresh_first`` or None for this red head."""
    ci = {
        "sha": p.head_sha,
        "red": p.red_checks,
        "pending": p.ci_pending,
        "runs": p.ci_runs,
    }
    return stale_summary_of(ci, p.head_sha)


__all__: list[str] = ["classify_stale_summary"]
