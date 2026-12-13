# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A ledger row is a live bus owner only while its owner claim lease holds (OMN-20730, slice S5)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.models.ci_red_triage import (
    ci_red_bus_owner_of_row,
    ci_red_owner_run_id,
)

NOW = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
MATCH = "timezone"
KEY = "cause:OmniNode-ai/omniclaude:0123456789ab"


def _row(**fields: object) -> dict[str, object]:
    return {
        "repo": "OmniNode-ai/omniclaude",
        "pr_number": 4821,
        "evidence": f"claim=owner owner_key={KEY} run_id={ci_red_owner_run_id(KEY)} decision_key=d",
        "next_check_at": NOW + timedelta(minutes=5),
        **fields,
    }


@pytest.mark.unit
def test_a_live_owner_claim_names_repo_pr_and_owner_key() -> None:
    assert ci_red_bus_owner_of_row(_row(), NOW) == (
        "OmniNode-ai/omniclaude",
        4821,
        KEY,
    )


@pytest.mark.unit
def test_an_expired_claim_owns_nothing() -> None:
    assert (
        ci_red_bus_owner_of_row(_row(next_check_at=NOW - timedelta(seconds=1)), NOW)
        is None
    )


@pytest.mark.unit
def test_a_decision_row_is_not_an_owner_claim() -> None:
    assert (
        ci_red_bus_owner_of_row(_row(evidence="decision=x start=withheld"), NOW) is None
    )


@pytest.mark.unit
def test_an_unreadable_lease_is_refused_not_read_as_released() -> None:
    with pytest.raises(ValueError, match=MATCH):
        ci_red_bus_owner_of_row(_row(next_check_at="2026-12-12T12:05:00"), NOW)
