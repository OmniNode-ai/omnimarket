# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The facts of a merged pull request, kept for the life of the process (OMN-27905).

The head, merge commit and merge time of a MERGED pull request never change. Listing
the merged PRs of a ticket that has 565 of them reads each one through the gateway
(0.96 s a read, measured on the dev runtime). Without a kept copy, every
dod-verify-start record for that ticket re-read all of them and ran into the 600 s
dispatch deadline, so the consumer group committed one record per 10 minutes.

A read that the dispatch budget has no time left for is refused and never started.
The listing stops there, and the next dispatch resumes from the facts this one kept.
"""

from __future__ import annotations

from omnimarket.nodes.node_dod_verify.models.model_durable_evidence_gate import (
    ModelTicketMergedPr,
)
from omnimarket.nodes.node_dod_verify.services.dispatch_budget import (
    DISPATCH_BUDGET_MARKER,
    budget_exhausted,
)

_KEPT: dict[tuple[str, int], ModelTicketMergedPr] = {}


def kept_or_refused(repo: str, number: int) -> ModelTicketMergedPr | str | None:
    """The kept facts, a refusal when the budget is spent, or ``None`` to read them."""
    kept = _KEPT.get((repo, number))
    if kept is not None:
        return kept
    if budget_exhausted():
        return (
            f"{repo}#{number}: {DISPATCH_BUDGET_MARKER} the dispatch's "
            "wall-clock budget was spent reading the ticket's merged pull "
            "requests; the facts read so far are kept for the next dispatch"
        )
    return None


def view_complete(data: object) -> bool:
    """Whether a PR view settles the facts: not merged, or merged with all three."""
    if not isinstance(data, dict):
        return False
    if str(data.get("state") or "").upper() != "MERGED":
        return True
    merge = data.get("mergeCommit")
    return (
        bool(data.get("headRefOid"))
        and bool(data.get("mergedAt"))
        and isinstance(merge, dict)
        and bool(merge.get("oid"))
    )


def keep_from_view(repo: str, number: int, view: object) -> ModelTicketMergedPr | None:
    """The facts of a complete view, kept; ``None`` when the PR is not merged."""
    assert isinstance(view, dict)
    if str(view.get("state") or "").upper() != "MERGED":
        return None
    merge = view["mergeCommit"]
    assert isinstance(merge, dict)
    facts = ModelTicketMergedPr(
        repo=repo,
        pr_number=number,
        head_sha=str(view["headRefOid"]),
        merge_commit_sha=str(merge["oid"]),
        merged_at=str(view["mergedAt"]),
    )
    _KEPT[(repo, number)] = facts
    return facts


__all__: list[str] = ["keep_from_view", "kept_or_refused", "view_complete"]
