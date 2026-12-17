# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule: close only when every criterion has a passing check, or (checks absent) a SEEN RUNNING
reading and every criterion ticked. Each test loosens one condition and expects the ticket to be left."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_decision import (
    SprintCloserDecision,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_sources import (
    last_fingerprint,
    map_dod_checks,
    parse_criteria,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    EnumCloserAction,
    EnumCloserVerdict,
    ModelCheckResult,
    ModelTicketEvidence,
)

pytestmark = pytest.mark.unit

PASS, FAIL, NOT_RUN = (
    EnumCheckStatus.PASS,
    EnumCheckStatus.FAIL,
    EnumCheckStatus.NOT_RUN,
)


def _ev(**kw: object) -> ModelTicketEvidence:
    base: dict[str, object] = {
        "ticket_id": "OMN-1",
        "criteria": ("AC1", "AC2"),
        "contract_ref": "OmniNode-ai/omnimarket@abc:contracts/OMN-1.yaml",
        "checks": (
            ModelCheckResult(evidence_id="c1", status=PASS, binds=("AC1",)),
            ModelCheckResult(evidence_id="c2", status=PASS, binds=("AC2",)),
        ),
    }
    base.update(kw)
    return ModelTicketEvidence.model_validate(base)


def test_all_checks_passing_closes() -> None:
    el = decide_eligibility(_ev())
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "checks"
    assert not el.missing
    assert any("c1 passed (binds AC1)" in e for e in el.evidence)


def test_unbound_criterion_is_left() -> None:
    el = decide_eligibility(_ev(criteria=("AC1", "AC2", "AC3")))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("AC3 is bound by no dod_verify check" in m for m in el.missing)


@pytest.mark.parametrize("status", [FAIL, NOT_RUN])
def test_failing_or_unrun_check_is_left(status: EnumCheckStatus) -> None:
    checks = (
        ModelCheckResult(evidence_id="c1", status=PASS, binds=("AC1",)),
        ModelCheckResult(
            evidence_id="c2", status=status, binds=("AC2",), detail="exit 1"
        ),
    )
    el = decide_eligibility(_ev(checks=checks))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("c2" in m and "exit 1" in m for m in el.missing)


def test_failing_unbound_gate_check_is_left() -> None:
    checks = (
        ModelCheckResult(evidence_id="c1", status=PASS, binds=("AC1",)),
        ModelCheckResult(evidence_id="c2", status=PASS, binds=("AC2",)),
        ModelCheckResult(evidence_id="durable_gate::contract_on_occ_main", status=FAIL),
    )
    assert decide_eligibility(_ev(checks=checks)).verdict is EnumCloserVerdict.LEAVE


def test_checks_absent_without_seen_running_is_left() -> None:
    el = decide_eligibility(
        _ev(
            checks=(), contract_error="CONTRACT_MISSING", criteria_ticked=("AC1", "AC2")
        )
    )
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any(
        "no SEEN RUNNING reading" in m and "CONTRACT_MISSING" in m for m in el.missing
    )


def test_checks_absent_seen_running_but_criterion_unticked_is_left() -> None:
    el = decide_eligibility(
        _ev(checks=(), seen_running=("ledger row t",), criteria_ticked=("AC1",))
    )
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("AC2" in m for m in el.missing)


def test_checks_absent_seen_running_and_criteria_met_closes() -> None:
    el = decide_eligibility(
        _ev(checks=(), seen_running=("ledger row t",), criteria_ticked=("AC1", "AC2"))
    )
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "seen_running"


def test_no_criteria_is_left() -> None:
    assert decide_eligibility(_ev(criteria=())).verdict is EnumCloserVerdict.LEAVE


def test_collaborator_ticket_gets_evidence_comment_not_done() -> None:
    d = SprintCloserDecision("t (m)").handle(
        _ev(is_collaborator=True, assignee="Someone Else")
    )
    assert d.action is EnumCloserAction.COMMENT_EVIDENCE
    assert d.comment is not None
    assert d.comment.startswith("actor: t (m)\n")


def test_owner_ticket_is_set_done_and_unchanged_reason_is_not_recommented() -> None:
    assert (
        SprintCloserDecision("t (m)").handle(_ev()).action is EnumCloserAction.SET_DONE
    )
    left = _ev(criteria=("AC1", "AC2", "AC3"))
    first = SprintCloserDecision("t (m)").handle(left)
    assert first.action is EnumCloserAction.COMMENT_MISSING
    assert first.comment
    assert last_fingerprint([first.comment]) == first.fingerprint
    again = SprintCloserDecision("other (m)", first.fingerprint).handle(left)
    assert again.action is EnumCloserAction.NO_CHANGE
    assert again.comment is None


def test_parse_criteria_and_dod_mapping() -> None:
    labels, ticked = parse_criteria(
        "## AC\n\n- [ ] AC1: a\n- [x] AC2: b\n- [ ] AC1: dup\ntext AC9\n"
    )
    assert labels == ("AC1", "AC2")
    assert ticked == ("AC2",)
    ref, err, checks = map_dod_checks(
        {
            "contract_repository": "OmniNode-ai/x",
            "contract_commit_sha": "0123456789abcdef",
            "contract_repo_path": "c",
            "checks": [
                {"evidence_id": "a", "status": "verified", "binds_ac": ["AC1"]},
                {
                    "evidence_id": "b",
                    "status": "skipped",
                    "binds_ac": ["AC2"],
                    "message": "stale",
                },
            ],
        }
    )
    assert ref == "OmniNode-ai/x@0123456789ab:c"
    assert err is None
    assert [c.status for c in checks] == [PASS, NOT_RUN]
    ref, err, checks = map_dod_checks(
        {
            "checks": [
                {
                    "evidence_id": "contract",
                    "status": "failed",
                    "message": "CONTRACT_MISSING: none",
                }
            ]
        }
    )
    assert ref is None
    assert checks == ()
    assert err == "CONTRACT_MISSING: none"


# The merged_pr basis (OMN-25856): a merged PR that names the ticket closes it when no check ran.
# Draft from the lab model (onex delegate run 4c649188-add5-45df-9ffa-20639ab1bc95), assertions reworked.
def _pr_ev(**kw: object) -> ModelTicketEvidence:
    base: dict[str, object] = {
        "ticket_id": "OMN-1",
        "criteria": (),
        "checks": (),
        "state": "In Progress",
        "merged_prs": ("OmniNode-ai/omnimarket#7",),
        "open_prs": (),
        "child_count": 0,
    }
    base.update(kw)
    return ModelTicketEvidence.model_validate(base)


def test_merged_pr_closes() -> None:
    el = decide_eligibility(_pr_ev())
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "merged_pr"
    assert any("OmniNode-ai/omnimarket#7" in e for e in el.evidence)


def test_merged_pr_epic_is_left() -> None:
    el = decide_eligibility(_pr_ev(child_count=2))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("epic" in m for m in el.missing)


def test_merged_pr_with_open_pr_is_left() -> None:
    el = decide_eligibility(_pr_ev(open_prs=("OmniNode-ai/omnimarket#9",)))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("open-pr" in m for m in el.missing)


def test_no_merged_pr_is_left() -> None:
    el = decide_eligibility(_pr_ev(merged_prs=()))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("no-merged-pr" in m for m in el.missing)


def test_merged_pr_with_unread_children_is_left() -> None:
    el = decide_eligibility(_pr_ev(child_count=None))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("child" in m for m in el.missing)


def test_unread_merged_prs_keeps_old_behaviour() -> None:
    el = decide_eligibility(_pr_ev(merged_prs=None))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("SEEN RUNNING" in m for m in el.missing)


def test_checks_basis_unchanged_when_a_merged_pr_is_present() -> None:
    el = decide_eligibility(
        _ev(merged_prs=("OmniNode-ai/omnimarket#7",), child_count=0)
    )
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "checks"


def test_failing_check_still_leaves_with_a_merged_pr() -> None:
    checks = (ModelCheckResult(evidence_id="c1", status=FAIL, binds=("AC1",)),)
    el = decide_eligibility(
        _ev(
            criteria=("AC1",),
            checks=checks,
            merged_prs=("OmniNode-ai/omnimarket#7",),
            child_count=0,
        )
    )
    assert el.verdict is EnumCloserVerdict.LEAVE


def test_seen_running_basis_unchanged_without_a_merged_pr() -> None:
    el = decide_eligibility(
        _pr_ev(
            merged_prs=None,
            criteria=("AC1",),
            criteria_ticked=("AC1",),
            seen_running=("integration row r1",),
        )
    )
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "seen_running"
