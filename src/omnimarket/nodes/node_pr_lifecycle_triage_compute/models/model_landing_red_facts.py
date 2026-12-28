# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One head's red check names and runs, for the landing red class."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict

# Jobs that only report their sibling jobs' results (names match whole, ignoring case).
LANDING_AGGREGATE_CHECKS: tuple[str, ...] = ("CI Summary", "validate-plugin", "ci")

# The hostile-review family (OMN-20067): "Hostile Review Gate" and "Hostile Reviewer (adversarial gate)". By their
# workflow's contract they never fail on a finding: a red is an upstream change-control preflight failure or a
# degraded reviewer quorum. Neither is a code red. The "Hostile Review Thread Gate" (OMN-17427) is not in the
# family: it fails on a finding left without a ``fixed-in <sha>`` or ``rejected: <reason>`` reply, the pull
# request's own red that a worker clears with ``onex scm pr-thread-reply``. A reviewer rerun does not clear it, so it
# stays in the worker's red names.
REVIEWER_POOL_RE = re.compile(r"hostile review(?!\s+thread gate)", re.I)


class ModelLandingRedFacts(BaseModel):
    """``runs`` are the watcher rows for this head; ``annotations`` is None unless the caller reads them
    (cause mode); ``cancelled`` is the head's cancelled check copies, passed only under a stale-refresh node.
    ``failure_logs`` maps a check name to that failing job's log text; ``online_runner_labels`` is one tuple of
    labels per runner that fleet-status reads ONLINE (None means fleet-status was not read).
    ``aggregate_checks`` names the jobs that only report their siblings' results."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    red: tuple[str, ...]
    runs: tuple[tuple[str | None, ...], ...] = ()
    companion_merged: bool
    edge_fired: bool = False
    annotations: dict[str, str | None] | None = None
    cancelled: tuple[str, ...] = ()
    failure_logs: dict[str, str | None] | None = None
    online_runner_labels: tuple[tuple[str, ...], ...] | None = None
    aggregate_checks: tuple[str, ...] = LANDING_AGGREGATE_CHECKS


__all__: list[str] = [
    "LANDING_AGGREGATE_CHECKS",
    "REVIEWER_POOL_RE",
    "ModelLandingRedFacts",
]
