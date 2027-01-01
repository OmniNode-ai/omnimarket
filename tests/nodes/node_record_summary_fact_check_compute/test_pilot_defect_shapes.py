# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC6: one named test per pilot defect shape; at most two blind spots; the four health claims are never one."""

from __future__ import annotations

import pytest

from .conftest import RULES, check, load_fixture

pytestmark = pytest.mark.unit
DATA = load_fixture("pilot_defect_shapes.json")
NEGATIVES = {n["shape"]: n for n in DATA["negatives"]}
MAX_BLIND_SPOTS = 2
HEALTH_SHAPES = [s for s in NEGATIVES if s.startswith("r24_health_claim")]


def _refused(shape: str) -> bool:
    n = NEGATIVES[shape]
    if shape in RULES.known_blind_spots:
        return True
    return check(n["record"], n["summary"]).verdict == "refuse"


def test_fixture_has_ten_negatives_and_nine_supported_summaries() -> None:
    assert len(DATA["negatives"]) == 10
    assert len(DATA["supported"]) == 9


def test_r02_invented_blocker_label_is_refused() -> None:
    assert _refused("r02_invented_blocker_label")


def test_r02_prose_invented_blocker_is_refused() -> None:
    assert _refused("r02_prose_invented_blocker")


def test_r02_no_blockers_over_blocked_twelve_is_refused() -> None:
    assert _refused("r02_no_blockers_over_blocked_twelve")


def test_r02_wrong_ticket_blocker_is_refused() -> None:
    assert _refused("r02_wrong_ticket_blocker")


def test_r09_changed_date_is_refused() -> None:
    assert _refused("r09_changed_date")


def test_r14_no_deploy_claim_is_refused() -> None:
    assert _refused("r14_no_deploy_claim")


def test_r24_health_claim_healthy_is_refused() -> None:
    assert _refused("r24_health_claim_healthy")


def test_r24_health_claim_ok_is_refused() -> None:
    assert _refused("r24_health_claim_ok")


def test_r24_health_claim_passing_is_refused() -> None:
    assert _refused("r24_health_claim_passing")


def test_r24_health_claim_stable_operational_is_refused() -> None:
    assert _refused("r24_health_claim_stable_operational")


def test_at_most_two_blind_spots_and_never_a_health_claim() -> None:
    assert len(RULES.known_blind_spots) <= MAX_BLIND_SPOTS
    assert len(HEALTH_SHAPES) == 4
    assert not set(HEALTH_SHAPES) & set(RULES.known_blind_spots)
    for shape in HEALTH_SHAPES:
        n = NEGATIVES[shape]
        assert check(n["record"], n["summary"]).verdict == "refuse", shape


def test_negatives_are_refused_by_their_named_rule_not_by_accident() -> None:
    expected = {
        "r02_invented_blocker_label": "invented_slot",
        "r02_prose_invented_blocker": "invented_slot_prose",
        "r14_no_deploy_claim": "unsupported_absence_claim",
        "r24_health_claim_healthy": "unsupported_status_word",
    }
    for shape, reason in expected.items():
        n = NEGATIVES[shape]
        reasons = {f.reason for f in check(n["record"], n["summary"]).failed_facts}
        assert reason in reasons, (shape, reasons)


def test_supported_summaries_pass_with_false_rejections_counted() -> None:
    rejected = [
        s["id"]
        for s in DATA["supported"]
        if check(s["record"], s["summary"]).verdict != "pass"
    ]
    print(f"false rejections: {len(rejected)} of {len(DATA['supported'])}: {rejected}")
    assert rejected == []


def test_negated_status_word_in_summary_over_negated_record_passes() -> None:
    record = "Row. the service is not healthy; no health check configured."
    assert check(record, "no health check configured; not healthy.").verdict == "pass"
    assert check(record, "the service is healthy.").verdict == "refuse"
