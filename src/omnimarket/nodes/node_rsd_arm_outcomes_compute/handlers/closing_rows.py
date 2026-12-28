# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which start one closing row ends (OMN-28582). Pure: the job reduction and the ticket reduction both use its answer."""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import UTC, datetime

from omnimarket.nodes.node_rsd_arm_outcomes_compute.models.model_rsd_arm_outcomes import (
    EnumClosingRefusal,
    ModelClaimStart,
    ModelClosingFacts,
)


def decide_closing_row(
    end: ModelClosingFacts,
    starts: Sequence[ModelClaimStart],
    covers_from: datetime,
) -> ModelClaimStart | EnumClosingRefusal:
    """The start ``end`` closes, or why it closes none. ``starts`` are the earlier CLAIMs of ``end``'s lane, closed ones too."""
    if end.names:
        distinct = {name.strip() for name in end.names}
        if distinct == {""}:
            return EnumClosingRefusal.BLANK_NAME
        if len(distinct) > 1:
            return EnumClosingRefusal.TWO_NAMES
        value = next(iter(distinct))
        match = re.match(
            r"^(?:CLAIM )?(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)(?=\s|$)", value
        )
        if match is None:
            return EnumClosingRefusal.UNKNOWN_CLAIM
        lane_match = re.search(r"(?:^|\s)lane=(\S+)", value)
        if lane_match is not None and lane_match.group(1) != end.lane:
            return EnumClosingRefusal.UNKNOWN_CLAIM
        try:
            stamp = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            )
        except ValueError:
            return EnumClosingRefusal.UNKNOWN_CLAIM
        if stamp > end.at:
            return EnumClosingRefusal.FUTURE_CLAIM
        same = [start for start in starts if start.at == stamp]
        if not same:
            return (
                EnumClosingRefusal.NOT_OBSERVED
                if stamp < covers_from
                else EnumClosingRefusal.UNKNOWN_CLAIM
            )
        ticket_fits = [start for start in same if _ticket_fits(start, end)]
        if not ticket_fits:
            return EnumClosingRefusal.WRONG_TICKET
        run_fits = [start for start in ticket_fits if _run_fits(start, end)]
        if not run_fits:
            return EnumClosingRefusal.RUN_MISMATCH
        if len(run_fits) > 1:
            return EnumClosingRefusal.AMBIGUOUS_CLAIM
        only = run_fits[0]
        if only.closed:
            return EnumClosingRefusal.ALREADY_CLOSED
        return only
    if not end.tickets:
        return EnumClosingRefusal.NO_TICKET
    candidates = [
        start
        for start in starts
        if not start.closed and _ticket_fits(start, end) and _run_fits(start, end)
    ]
    if not candidates:
        return EnumClosingRefusal.NO_OPEN_CLAIM
    return max(candidates, key=lambda start: (start.at, start.row))


def _ticket_fits(start: ModelClaimStart, end: ModelClosingFacts) -> bool:
    return (
        not end.tickets or start.tickets <= end.tickets or end.tickets <= start.tickets
    )


def _run_fits(start: ModelClaimStart, end: ModelClosingFacts) -> bool:
    return not end.run or not start.run or end.run == start.run
