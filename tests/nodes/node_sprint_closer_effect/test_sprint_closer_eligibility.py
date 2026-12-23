# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one eligibility rule: on the checks basis, close only when every criterion has a passing check that answers its
falsifier. Each test loosens one condition and expects the ticket to be left."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    decide_eligibility,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_decision import (
    SprintCloserDecision,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    parse_falsifiers,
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


def _check(
    evidence_id: str,
    label: str,
    status: EnumCheckStatus = PASS,
    detail: str = "",
) -> ModelCheckResult:
    return ModelCheckResult(
        evidence_id=evidence_id,
        status=status,
        binds=(label,),
        detail=detail,
        proof_class="behavior",
        test_commands=(f"uv run pytest tests/test_{label.lower()}.py -q",),
    )


_FALSIFIERS = parse_falsifiers(
    "- [ ] AC1: a -- falsifier: uv run pytest tests/test_ac1.py -q\n"
    "- [ ] AC2: b -- falsifier: uv run pytest tests/test_ac2.py -q\n"
)


def _ev(**kw: object) -> ModelTicketEvidence:
    base: dict[str, object] = {
        "ticket_id": "OMN-1",
        "criteria": ("AC1", "AC2"),
        "contract_ref": "OmniNode-ai/omnimarket@abc:contracts/OMN-1.yaml",
        "falsifiers": _FALSIFIERS,
        "checks": (_check("c1", "AC1"), _check("c2", "AC2")),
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
    checks = (_check("c1", "AC1"), _check("c2", "AC2", status, "exit 1"))
    el = decide_eligibility(_ev(checks=checks))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("c2" in m and "exit 1" in m for m in el.missing)


def test_failing_unbound_gate_check_is_left() -> None:
    checks = (
        _check("c1", "AC1"),
        _check("c2", "AC2"),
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


def test_checks_absent_seen_running_and_criteria_ticked_is_left() -> None:
    el = decide_eligibility(
        _ev(checks=(), seen_running=("ledger row t",), criteria_ticked=("AC1", "AC2"))
    )
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert el.basis == ""
    assert any("SEEN RUNNING: ledger row t" in e for e in el.evidence)
    assert any("no criterion's falsifier is answered" in m for m in el.missing)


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
        SprintCloserDecision("t (m)").handle(_ev(assignee="Owner")).action
        is EnumCloserAction.SET_DONE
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


# The second basis: a merged PR that names the ticket (the closer's by-PR ruling), decided by closer_by_pr_rules.decide.
def _by_pr(**kw: object) -> ModelTicketEvidence:
    base: dict[str, object] = {
        "ticket_id": "OMN-1",
        "criteria": ("AC1",),
        "checks": (),
        "merged_prs": ("OmniNode-ai/omnimarket#10",),
        "open_prs": (),
        "child_count": 0,
    }
    base.update(kw)
    return ModelTicketEvidence.model_validate(base)


def test_merged_pr_alone_closes() -> None:
    el = decide_eligibility(_by_pr())
    assert el.verdict is EnumCloserVerdict.CLOSE
    assert el.basis == "merged_pr"
    assert any("OmniNode-ai/omnimarket#10" in e for e in el.evidence)
    assert not el.missing


@pytest.mark.parametrize(
    ("kw", "reason"),
    [
        ({"child_count": 2}, "epic"),
        ({"open_prs": ("OmniNode-ai/omnimarket#11",)}, "open-pr"),
        ({"merged_prs": ()}, "no-merged-pr"),
    ],
)
def test_by_pr_exceptions_leave_with_named_reason(
    kw: dict[str, object], reason: str
) -> None:
    el = decide_eligibility(_by_pr(**kw))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert el.basis == ""
    assert any(reason in m for m in el.missing)


def test_unread_child_count_is_left() -> None:
    el = decide_eligibility(_by_pr(child_count=None))
    assert el.verdict is EnumCloserVerdict.LEAVE
    assert any("child" in m for m in el.missing)


def test_merged_pr_does_not_override_failing_check() -> None:
    el = decide_eligibility(_by_pr(checks=(_check("c1", "AC1", FAIL),)))
    assert el.verdict is EnumCloserVerdict.LEAVE


def test_seen_running_alone_does_not_close_when_no_merged_pr() -> None:
    el = decide_eligibility(
        _by_pr(
            merged_prs=(),
            seen_running=("integration row r1",),
            criteria_ticked=("AC1",),
        )
    )
    assert el.verdict is EnumCloserVerdict.LEAVE
