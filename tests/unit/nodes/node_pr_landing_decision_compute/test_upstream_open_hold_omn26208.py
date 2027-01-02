# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No new fix worker after ``upstream_open`` until the upstream change moves (OMN-26208).

Replays the rows of omnimarket pull requests 9916 and 9928, whose fix workers ended
``external_blocker upstream_open`` on the draft pull request 9923: a worker was sent to 9916 again
fifteen minutes later, because the only hold was the controller's memory of the ref, which did not
reach the next tick. The decision now keeps the upstream ref and the head it had in its own record.
Each test names the break that turns it red.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from omnimarket.nodes.node_pr_landing_decision_compute import decide_landing
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingBriefClass,
    EnumLandingCi,
    EnumLandingExternalBlockerKind,
    EnumLandingMergeState,
    EnumLandingPrState,
    EnumLandingRedClass,
    EnumLandingResultKind,
    EnumLandingSuspension,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_decision import (
    ModelLandingDecision,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingBlockerRef,
    ModelLandingFacts,
    ModelLandingPrFacts,
    ModelLandingWorkerProbe,
    ModelLandingWorkerResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_state import (
    ModelLandingControllerState,
)

pytestmark = pytest.mark.unit

REPO = "OmniNode-ai/omnimarket"
HELD = f"{REPO}#9916"
OTHER = f"{REPO}#9928"
UPSTREAM = f"{REPO}#9923"
UPSTREAM_REF = "omnimarket#9923"
START = datetime(2027, 1, 1, 3, 40, tzinfo=UTC)
UPSTREAM_HEAD = "3" * 40
HEAD_1 = "a" * 40
HEAD_2 = "b" * 40


def _pr(key: str, head: str, **over: object) -> ModelLandingPrFacts:
    values: dict[str, object] = {
        "pr": key,
        "head_sha": head,
        "state": EnumLandingPrState.OPEN,
        "ci": EnumLandingCi.RED,
        "red_class": EnumLandingRedClass.PRODUCT,
        "red_checks": ("gate",),
        "created_at": START - timedelta(days=1),
        "blocker_refs": (
            ModelLandingBlockerRef(ref=f"self:{key}", state="head", head_sha=head),
        ),
    }
    values.update(over)
    return ModelLandingPrFacts.model_validate(values)


def _upstream(head: str = UPSTREAM_HEAD, **over: object) -> ModelLandingPrFacts:
    values: dict[str, object] = {"suspensions": (EnumLandingSuspension.DRAFT,)}
    values.update(over)
    return _pr(UPSTREAM, head, **values)


def _tick(
    n: int,
    state: ModelLandingControllerState,
    prs: tuple[ModelLandingPrFacts, ...],
    results: tuple[ModelLandingWorkerResult, ...] = (),
) -> ModelLandingDecision:
    return decide_landing(
        ModelLandingFacts(
            tick=n,
            observed_at=START + timedelta(minutes=5 * n),
            state=state,
            prs=prs,
            probes=tuple(
                ModelLandingWorkerProbe(
                    lease_id=le.lease_id, group_alive=False, tagged_alive=False
                )
                for le in state.leases
            ),
            results=results,
        )
    )


def _workers(decision: ModelLandingDecision) -> list[str]:
    return sorted(
        a.subject
        for a in decision.actions
        if a.kind is EnumLandingActionKind.DISPATCH_WORKER
    )


def _ended_upstream_open(
    *keys: str,
) -> tuple[ModelLandingControllerState, ModelLandingDecision]:
    """Send a worker to each key and read its ``upstream_open`` result the tick after."""
    prs = (*(_pr(k, HEAD_1) for k in keys), _upstream())
    first = _tick(1, ModelLandingControllerState(), prs)
    assert _workers(first) == sorted(keys)  # the control: a worker does go
    results = tuple(
        ModelLandingWorkerResult(
            lease_id=le.lease_id,
            pr=le.pr,
            kind=EnumLandingResultKind.EXTERNAL_BLOCKER,
            head_sha=HEAD_1,
            blocker_kind=EnumLandingExternalBlockerKind.UPSTREAM_OPEN,
            blocker_ref=UPSTREAM_REF,
        )
        for le in first.next_state.leases
    )
    read = tuple(
        _pr(
            k,
            HEAD_1,
            blocker_refs=(
                ModelLandingBlockerRef(ref=f"self:{k}", state="head", head_sha=HEAD_1),
                ModelLandingBlockerRef(
                    ref=UPSTREAM_REF, state="OPEN", head_sha=UPSTREAM_HEAD
                ),
            ),
        )
        for k in keys
    )
    second = _tick(2, first.next_state, (*read, _upstream()), results)
    assert _workers(second) == []
    return second.next_state, second


def test_neither_change_gets_a_second_worker_while_the_upstream_stands() -> None:
    """Red when the hold lives only in the facts: here the ref is gone from them."""
    state, _ = _ended_upstream_open(HELD, OTHER)
    for n in range(3, 20):
        later = _tick(n, state, (_pr(HELD, HEAD_1), _pr(OTHER, HEAD_1), _upstream()))
        assert _workers(later) == [], n
        state = later.next_state


def test_a_new_head_of_the_held_change_does_not_end_the_hold() -> None:
    state, _ = _ended_upstream_open(HELD)
    assert _workers(_tick(3, state, (_pr(HELD, HEAD_2), _upstream()))) == []


@pytest.mark.parametrize(
    ("name", "upstream"),
    [
        ("a new head", (_upstream("4" * 40),)),
        ("merged", (_upstream(state=EnumLandingPrState.MERGED),)),
        ("no longer among the open pull requests", ()),
    ],
)
def test_the_hold_ends_when_the_upstream_moves(
    name: str, upstream: tuple[ModelLandingPrFacts, ...]
) -> None:
    state, _ = _ended_upstream_open(HELD)
    moved = _tick(3, state, (_pr(HELD, HEAD_1), *upstream))
    assert _workers(moved) == [HELD], name
    assert moved.next_state.records[0].upstream_hold is None, name


def test_a_new_head_read_from_the_blocker_ref_ends_the_hold() -> None:
    """An upstream in no tick of its own is read from the ref the controller carries."""
    state, _ = _ended_upstream_open(HELD)

    def held(head: str) -> ModelLandingPrFacts:
        return _pr(
            HELD,
            HEAD_1,
            blocker_refs=(
                ModelLandingBlockerRef(ref=UPSTREAM_REF, state="OPEN", head_sha=head),
            ),
        )

    same = _tick(3, state, (held(UPSTREAM_HEAD),))
    assert _workers(same) == []
    assert _workers(_tick(4, same.next_state, (held("4" * 40),))) == [HELD]


def test_a_moved_upstream_still_gets_its_worker_after_a_tick_that_could_not_send() -> (
    None
):
    """Red when the ended hold is dropped before a worker goes: the open ref holds again."""
    state, _ = _ended_upstream_open(HELD)
    moved = (
        _pr(
            HELD,
            HEAD_1,
            blocker_refs=(
                ModelLandingBlockerRef(
                    ref=UPSTREAM_REF, state="OPEN", head_sha="4" * 40
                ),
            ),
        ),
    )
    busy = decide_landing(
        ModelLandingFacts(
            tick=3,
            observed_at=START + timedelta(minutes=15),
            state=state,
            prs=moved,
            load1=10_000.0,
        )
    )
    assert _workers(busy) == []
    assert _workers(_tick(4, busy.next_state, moved)) == [HELD]


def _proof_worker_ends_with_no_result(
    upstream: ModelLandingPrFacts,
) -> tuple[ModelLandingControllerState, ModelLandingDecision]:
    """After a fix worker ended upstream_open, HELD goes green with no Lab line, so a proof worker
    is sent; it ends with no result. Returns the state after it, and the tick that sent it."""
    state, _ = _ended_upstream_open(HELD)
    green = _pr(
        HELD,
        HEAD_2,
        ci=EnumLandingCi.GREEN,
        red_class=None,
        red_checks=(),
        merge_state=EnumLandingMergeState.CLEAN,
        lab_line={"named_head": None},
    )
    sent = _tick(3, state, (green, upstream))
    assert [
        a.brief.brief_class
        for a in sent.actions
        if a.brief is not None and a.subject == HELD
    ] == [EnumLandingBriefClass.PROOF]  # the control: a proof worker does go
    ended = _tick(4, sent.next_state, (green, upstream))
    assert ended.next_state.leases == ()
    return ended.next_state, sent


def test_a_proof_worker_sent_while_the_upstream_stands_keeps_the_hold() -> None:
    """Red when sending any worker drops the hold: a fix worker goes on an unmoved upstream."""
    state, sent = _proof_worker_ends_with_no_result(_upstream())
    assert sent.next_state.records[0].upstream_hold is not None
    assert _workers(_tick(5, state, (_pr(HELD, HEAD_2), _upstream()))) == []


def test_a_proof_worker_sent_after_the_upstream_moved_clears_the_hold() -> None:
    state, sent = _proof_worker_ends_with_no_result(_upstream("4" * 40))
    assert sent.next_state.records[0].upstream_hold is None
    assert _workers(_tick(5, state, (_pr(HELD, HEAD_2), _upstream("4" * 40)))) == [HELD]


def test_a_proof_worker_result_that_names_no_upstream_keeps_a_standing_hold() -> None:
    """Red when any later result replaces the hold, though the upstream has not moved."""
    state, _ = _ended_upstream_open(HELD)
    green = _pr(
        HELD,
        HEAD_2,
        ci=EnumLandingCi.GREEN,
        red_class=None,
        red_checks=(),
        merge_state=EnumLandingMergeState.CLEAN,
        lab_line={"named_head": None},
    )
    sent = _tick(3, state, (green, _upstream()))
    (lease,) = sent.next_state.leases
    result = ModelLandingWorkerResult(
        lease_id=lease.lease_id,
        pr=HELD,
        kind=EnumLandingResultKind.WAITING_CI,
        head_sha=HEAD_2,
    )
    read = _tick(4, sent.next_state, (green, _upstream()), (result,))
    assert read.next_state.records[0].upstream_hold is not None


def test_the_hold_survives_the_state_being_stored_and_read_back() -> None:
    state, _ = _ended_upstream_open(HELD)
    stored = ModelLandingControllerState.model_validate_json(state.model_dump_json())
    assert _workers(_tick(3, stored, (_pr(HELD, HEAD_2), _upstream()))) == []


def test_a_record_with_no_hold_is_stored_without_the_field() -> None:
    first = _tick(1, ModelLandingControllerState(), (_pr(HELD, HEAD_1),))
    assert "upstream_hold" not in first.next_state.model_dump_json()
