# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prior results text and escalation constants for the landing escalation plan node."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_pr_landing_escalation_plan_compute.handlers.handler_landing_blocked_head import (
    ESCALATION_DECIDE,
    ESCALATION_TRIAGE,
    prior_results_text,
)

pytestmark = pytest.mark.unit

VOID_LINE = "- blocker omnimarket#7968 is CLOSED: this claim is void"


def _row(
    lease_id: int = 64221,
    engine: str = "x",
    cls: str = "escalation_decide",
    kind: str = "external_blocker",
    blocker_ref: str = "omnimarket#7968",
    reason: str = "base-inherited, fixed by open omnimarket#7968",
) -> dict[str, str | int]:
    return {
        "lease_id": lease_id,
        "engine": engine,
        "class": cls,
        "kind": kind,
        "blocker_ref": blocker_ref,
        "reason": reason,
    }


def test_escplan_prior_text_voids_closed_blocker_refs() -> None:
    rows = [
        _row(lease_id=64221),
        _row(lease_id=64222),
        _row(lease_id=64223),
    ]
    ref_states = {"omnimarket#7968": "CLOSED"}
    text = prior_results_text(rows, ref_states)
    assert "fixed by open" not in text
    assert text.count(VOID_LINE) == 3


def test_escplan_prior_text_keeps_open_blocker_refs() -> None:
    rows = [
        _row(lease_id=64221),
        _row(lease_id=64222),
        _row(lease_id=64223),
    ]
    ref_states = {"omnimarket#7968": "OPEN"}
    text = prior_results_text(rows, ref_states)
    assert "fixed by open" in text


def test_escplan_prior_text_merged_voids_and_other_refs_untouched() -> None:
    rows = [
        _row(lease_id=64221, blocker_ref="omnimarket#7968"),
        _row(
            lease_id=64222,
            blocker_ref="omnimarket#8000",
            reason="base-inherited, fixed by open omnimarket#8000",
        ),
    ]
    ref_states = {"omnimarket#7968": "MERGED", "omnimarket#8000": "OPEN"}
    text = prior_results_text(rows, ref_states)
    assert "- blocker omnimarket#7968 is MERGED: this claim is void" in text
    assert "fixed by open omnimarket#8000" in text


def test_escplan_prior_text_empty_rows() -> None:
    text = prior_results_text([], {})
    assert text == "- none found in the controller's last worker directories"


def test_escplan_constants_contain_required_phrases() -> None:
    phrase1 = "same check name reads failure at the base tip now"
    phrase2 = "merge origin/{base} into the branch and push (fix_submitted)"
    assert phrase1 in ESCALATION_TRIAGE
    assert phrase2 in ESCALATION_TRIAGE
    assert phrase1 in ESCALATION_DECIDE
    assert phrase2 in ESCALATION_DECIDE
