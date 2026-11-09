# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""J-cycle (piece 14 to piece 9): landing's decision consumes piece 14's signed review receipt (OMN-22973).

Rebuild plan 4.1, J-cycle. Piece 14 (review) dispatches the voters, signs a receipt for the head and posts it; piece 9
(landing) decides whether the head merges. The join is run through the real handlers: piece 14's review dispatch and the
hosted gate that verifies its signature (both from the J14 rig, with only their ports faked), then the landing decision
through ``HandlerLandingJoinJCycle``. The fact the decision reads is built from what those two handlers produced: the
receipt as the gate read it, the verifier's answer on the signature, and the typed record of every rung the chain called.

AC1 (``-k typed_absent_rung``): the decision consumes the signed receipt, and a rung that did not answer is typed in what
it reads, never skipped silently. A rung the chain called and that was unavailable or timed out is named with its cause in
the join's answer; a record that drops such a rung, or names it with no cause, holds the head with a typed refusal.

AC2 (``-k invalidates_reading``): the floor draws piece 14's reading from its reading row. When the J-cycle reads broken
(piece 14 failed and piece 9 started anyway or answered nothing in time) the reading no longer stands: piece 14 draws NOT
WORKING and names the join. A join that refuses with a typed failure is the error shape, not a break, and invalidates nothing.

Injected breaks show the assertions can fail for real: a decision that ignores the review fact, a record collector that
drops the absent rung, and a floor overlay that lists no join for piece 14. The ``test_control_*`` tests pin them.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.emission_sink import ChainEmitter, InMemoryEmissionSink
from omnimarket.models.floor_17a import (
    ModelFloorReceiptInput,
    ModelFloorReceipts,
    ModelFloorSimple,
    ModelJoinDef,
    ModelPieceDef,
    ModelReadingRow,
)
from omnimarket.nodes.node_agent_review_dispatch_orchestrator.models import (
    EnumAgentReviewOutcome,
    ModelAgentReceipt,
    ModelAgentReviewTerminal,
)
from omnimarket.nodes.node_agent_review_gate_accept_effect.models import (
    EnumGateAcceptDecision,
)
from omnimarket.nodes.node_floor_emission_compute.handlers.handler_floor_receipt import (
    HandlerFloorReceipt,
)
from omnimarket.nodes.node_floor_simple_compute.handlers.handler_floor_simple import (
    HandlerFloorSimple,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers import (
    handler_pr_landing_decision as decision_module,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_landing_join_j_cycle import (
    HandlerLandingJoinJCycle,
    load_join_j_cycle_policy,
)
from omnimarket.nodes.node_pr_landing_decision_compute.handlers.handler_pr_landing_decision import (
    decide_landing,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.enum_landing import (
    EnumLandingActionKind,
    EnumLandingLandSkipReason,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_facts import (
    ModelLandingFacts,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_join_j_cycle import (
    EnumJoinJCycleOutcome,
    ModelJoinJCycleRequest,
    ModelJoinJCycleResult,
)
from omnimarket.nodes.node_pr_landing_decision_compute.models.model_landing_review_receipt import (
    EnumReviewRungState,
)
from tests.integration.test_join_j14 import (
    RECORDED_CREDIT_503,
    SignatureVerifier,
    _harness,
    _read_by_gate,
    _review_of,
)
from tests.nodes.node_floor_simple_compute.test_golden_and_error_chain_floor_simple_compute import (
    floor_input,
)
from tests.unit.nodes.node_agent_review_dispatch_orchestrator.support import (
    HEAD,
    KEY,
    MOVED,
    World,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 9, 12, 0, 0, tzinfo=UTC)
LANDING_PR = "OmniNode-ai/example#7"
POLICY = load_join_j_cycle_policy()
CHAIN_DEADLINE_S = 300
READING_MAX_AGE_S = 7200
REVIEW_NODE = "node_agent_review_dispatch_orchestrator"
#: The review overlay's rung order the J14 rig runs with when the harness rung is tried first.
ORDER = ("harness", "lab")
UNAVAILABLE_WORLD = {
    "lab_raises": {"harness-a"},
    "lab_error_text": {"harness-a": RECORDED_CREDIT_503},
}


class _Clock:
    """Moves one second per read, so a chain's events keep their order."""

    def __init__(self, start: datetime) -> None:
        self._t = start

    def __call__(self) -> datetime:
        self._t += timedelta(seconds=1)
        return self._t


# --- the review side: the real dispatch and gate, collected into the fact the decision reads ------------------------


async def _review(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    world: World | None = None,
    verify_head: str = HEAD,
    tamper: bool = False,
    drop_attempts_of: tuple[str, ...] = (),
) -> tuple[dict[str, Any], ModelAgentReviewTerminal]:
    """Run piece 14's dispatch and the gate over what it posted; return the fact the landing decision reads.

    ``tamper`` drops a voter after signing, so the verifier refuses the signature. ``drop_attempts_of`` is the injected
    break of a collector that loses the record of a rung the chain called.
    """
    h = _harness(monkeypatch, tmp_path, order=ORDER, world=world or World())
    terminal = await h.run(h.request())
    receipt: ModelAgentReceipt | None = h.world.stored.get(KEY)
    signed = None
    if receipt is not None:
        posted = (
            receipt.model_copy(update={"voters": receipt.voters[:1]})
            if tamper
            else receipt
        )
        gate = _read_by_gate(
            monkeypatch,
            tmp_path,
            [_review_of(posted, verify_head)],
            SignatureVerifier(),
            head=verify_head,
        )
        signed = {
            "receipt_id": receipt.id,
            "head_sha": receipt.head_sha,
            "signature_verified": gate.decision is EnumGateAcceptDecision.PASS_AGENT,
            "quorum_verdict": receipt.quorum_verdict,
        }
    fact = {
        "expected_rungs": list(ORDER),
        "rungs": [
            {
                "rung": a.rung,
                "identity": a.identity,
                "state": a.outcome.value,
                "cause": a.cause,
            }
            for a in terminal.attempts
            if a.identity not in drop_attempts_of
        ],
        "receipt": signed,
    }
    return fact, terminal


def _facts(review: dict[str, Any] | None, head: str = HEAD) -> ModelLandingFacts:
    row: dict[str, Any] = {
        "pr": LANDING_PR,
        "head_sha": head,
        "state": "open",
        "ci": "green",
        "merge_state": "clean",
        "created_at": "2026-11-09T11:00:00Z",
    }
    if review is not None:
        row["review_receipt"] = review
    return ModelLandingFacts.model_validate(
        {
            "tick": 5,
            "observed_at": NOW.isoformat(),
            "prs": [row],
            "state": {"last_tick": 4, "records": []},
        }
    )


class _Rig:
    """The in-memory backend: an emission sink, a clock, the join handler."""

    def __init__(self) -> None:
        self.sink = InMemoryEmissionSink()
        self.clock = _Clock(NOW - timedelta(minutes=10))
        self.join = HandlerLandingJoinJCycle(
            sink=self.sink, policy=POLICY, clock=self.clock, backend="in_memory"
        )

    def review_chain(self, cid: str, *, golden: bool) -> None:
        """Piece 14 as the review dispatch answers: a start, then a success or a typed failure."""
        chain = ChainEmitter(
            self.sink,
            node=REVIEW_NODE,
            piece=POLICY.from_piece,
            clock=self.clock,
            correlation_id=cid,
            backend="in_memory",
        )
        chain.start()
        if golden:
            chain.success({"receipts_signed": 1})
        else:
            chain.failure("review_not_completed", "no rung could answer")

    def join_for(
        self, cid: str, review: dict[str, Any] | None
    ) -> ModelJoinJCycleResult:
        return self.join.handle(
            ModelJoinJCycleRequest(
                correlation_id=cid, pr=LANDING_PR, facts=_facts(review)
            )
        )


def _merges(facts: ModelLandingFacts) -> list[str]:
    return [
        a.head_sha or ""
        for a in decide_landing(facts).actions
        if a.kind is EnumLandingActionKind.MERGE and a.subject == LANDING_PR
    ]


def _skip(facts: ModelLandingFacts) -> EnumLandingLandSkipReason | None:
    rows = [s for s in decide_landing(facts).land_skips if s.pr == LANDING_PR]
    return rows[0].reason if rows else None


def _receipts(sink: InMemoryEmissionSink, *, now: datetime = NOW) -> ModelFloorReceipts:
    return HandlerFloorReceipt().handle(
        ModelFloorReceiptInput(
            now=now,
            emissions=tuple(sink.events),
            pieces=tuple(
                ModelPieceDef(piece=p, name=f"piece {p}", reading_max_age_s=86400)
                for p in (POLICY.from_piece, POLICY.to_piece)
            ),
            joins=(
                ModelJoinDef(
                    id=POLICY.join_id,
                    from_piece=POLICY.from_piece,
                    to_piece=POLICY.to_piece,
                    label="review back to landing",
                ),
            ),
            freshness_max_age_s=86400,
            error_max_age_s=86400,
            chain_deadline_s=CHAIN_DEADLINE_S,
        )
    )


def _join_state(sink: InMemoryEmissionSink) -> str:
    return next(j for j in _receipts(sink).joins if j.join == POLICY.join_id).state


# --- AC1: the decision consumes the signed receipt; an absent rung is typed ---------------------------------------------


async def test_golden_signed_receipt_merges_and_names_the_typed_absent_rung(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, terminal = await _review(
        monkeypatch, tmp_path, world=World(**UNAVAILABLE_WORLD)
    )
    assert terminal.outcome is EnumAgentReviewOutcome.COMPLETED
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.MERGEABLE
    assert answer.merge_head == HEAD
    assert [(r.rung, r.identity, r.state, r.cause) for r in answer.absent_rungs] == [
        ("harness", "harness-a", EnumReviewRungState.UNAVAILABLE, "ConnectionError")
    ]
    assert "harness-a unavailable (ConnectionError)" in answer.detail
    assert [e.phase for e in rig.sink.events if e.piece == POLICY.to_piece] == [
        "start",
        "success",
    ]
    assert _merges(_facts(fact)) == [HEAD]


async def test_golden_typed_absent_rung_none_when_every_rung_answered(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path)
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.MERGEABLE
    assert answer.absent_rungs == ()


async def test_error_typed_absent_rung_dropped_from_the_record_holds_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(
        monkeypatch,
        tmp_path,
        world=World(**UNAVAILABLE_WORLD),
        drop_attempts_of=("harness-a",),
    )
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_UNTYPED_RUNG
    assert answer.failure_code == POLICY.untyped_rung_failure_code
    assert answer.merge_head is None
    assert "harness" in answer.detail
    assert _skip(_facts(fact)) is EnumLandingLandSkipReason.REVIEW_RUNG_UNTYPED
    assert _merges(_facts(fact)) == []
    # The refusal is the join's error shape: piece 9 never started.
    assert [e.phase for e in rig.sink.events if e.piece == POLICY.to_piece] == [
        "failure"
    ]


async def test_error_typed_absent_rung_with_no_cause_holds_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path, world=World(**UNAVAILABLE_WORLD))
    fact["rungs"][0]["cause"] = ""
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_UNTYPED_RUNG
    assert "no cause" in answer.detail


async def test_error_typed_absent_rung_on_every_rung_leaves_no_receipt_and_names_all(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(
        lab_raises={"lab-a", "lab-b", "harness-a"},
        lab_error_text={"lab-a": RECORDED_CREDIT_503},
    )
    fact, terminal = await _review(monkeypatch, tmp_path, world=world)
    assert terminal.outcome is EnumAgentReviewOutcome.REFUSED
    assert fact["receipt"] is None
    rig = _Rig()
    rig.review_chain("cid-1", golden=False)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_MISSING
    assert answer.failure_code == POLICY.missing_failure_code
    assert sorted(r.identity for r in answer.absent_rungs) == [
        "harness-a",
        "lab-a",
        "lab-b",
    ]
    assert {r.cause for r in answer.absent_rungs} == {"ConnectionError"}
    assert _skip(_facts(fact)) is EnumLandingLandSkipReason.REVIEW_RECEIPT_MISSING


async def test_error_a_receipt_the_verifier_refuses_holds_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path, tamper=True)
    assert fact["receipt"]["signature_verified"] is False
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_UNSIGNED
    assert answer.failure_code == POLICY.unsigned_failure_code
    assert _merges(_facts(fact)) == []


async def test_error_a_receipt_for_another_head_holds_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path)
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    request = ModelJoinJCycleRequest(
        correlation_id="cid-1", pr=LANDING_PR, facts=_facts(fact, head=MOVED)
    )
    answer = rig.join.handle(request)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_WRONG_HEAD
    assert _merges(_facts(fact, head=MOVED)) == []


async def test_error_a_blocked_quorum_holds_the_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path)
    fact["receipt"]["quorum_verdict"] = "blocked"
    rig = _Rig()
    rig.review_chain("cid-1", golden=True)

    answer = rig.join_for("cid-1", fact)

    assert answer.outcome is EnumJoinJCycleOutcome.HELD_BLOCKED
    assert answer.failure_code == POLICY.blocked_failure_code


async def test_golden_a_pr_with_no_review_fact_decides_as_before() -> None:
    assert _merges(_facts(None)) == [HEAD]
    rig = _Rig()
    with pytest.raises(ValueError, match="no review_receipt fact"):
        rig.join_for("cid-1", None)


async def test_golden_and_error_typed_absent_rung_chains_read_passed_on_the_floor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good, _ = await _review(monkeypatch, tmp_path, world=World(**UNAVAILABLE_WORLD))
    bad, _ = await _review(
        monkeypatch,
        tmp_path,
        world=World(**UNAVAILABLE_WORLD),
        drop_attempts_of=("harness-a",),
    )
    rig = _Rig()
    rig.review_chain("cid-golden", golden=True)
    rig.join_for("cid-golden", good)
    assert _join_state(rig.sink) == "golden_only"
    rig.review_chain("cid-error", golden=False)
    rig.join_for("cid-error", bad)
    assert _join_state(rig.sink) == "passed"


async def test_control_typed_absent_rung_a_decision_that_ignores_the_review_merges_an_unsigned_head(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    fact, _ = await _review(monkeypatch, tmp_path, tamper=True)
    assert _merges(_facts(fact)) == []
    monkeypatch.setattr(decision_module, "read_review_receipt", lambda _pr: None)
    assert _merges(_facts(fact)) == [HEAD]


# --- AC2: a failure of the join invalidates piece 14's reading ----------------------------------------------------------


def _reading_row(*, state: str = "WORKING") -> ModelReadingRow:
    probed = NOW - timedelta(seconds=600)
    return ModelReadingRow(
        piece=POLICY.from_piece,
        state=state,
        probed_at=probed,
        published_at=probed,
        max_age_s=READING_MAX_AGE_S,
        reason="",
    )


def _floor(sink: InMemoryEmissionSink, *, listed: bool = True) -> ModelFloorSimple:
    base = floor_input(go_given_through=POLICY.from_piece)
    rebuild = base.overlay.rebuild.model_copy(
        update={"piece_joins": {POLICY.from_piece: (POLICY.join_id,)} if listed else {}}
    )
    return HandlerFloorSimple().handle(
        base.model_copy(
            update={
                "now": NOW,
                "overlay": base.overlay.model_copy(update={"rebuild": rebuild}),
                "receipts": _receipts(sink),
                "readings": {POLICY.from_piece: _reading_row()},
            }
        )
    )


def _piece14(doc: ModelFloorSimple) -> Any:
    return next(p for p in doc.pieces if p.piece == POLICY.from_piece)


def _break_join(rig: _Rig, cid: str) -> None:
    """Piece 14 failed and the decision started anyway: the break the floor's fold names for a join."""
    rig.review_chain(cid, golden=False)
    ChainEmitter(
        rig.sink,
        node=POLICY.emission_node,
        piece=POLICY.to_piece,
        clock=rig.clock,
        correlation_id=cid,
        backend="in_memory",
    ).start()


async def test_golden_join_passing_leaves_piece_14_reading_standing_and_invalidates_reading_of_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    good, _ = await _review(monkeypatch, tmp_path)
    bad, _ = await _review(monkeypatch, tmp_path, tamper=True)
    rig = _Rig()
    rig.review_chain("cid-golden", golden=True)
    rig.join_for("cid-golden", good)
    rig.review_chain("cid-error", golden=False)
    rig.join_for("cid-error", bad)
    assert _join_state(rig.sink) == "passed"

    row = _piece14(_floor(rig.sink))

    assert (row.status, row.reading_state) == ("working", "WORKING")
    assert "J-cycle" not in row.text


async def test_error_a_typed_refusal_is_not_a_failure_and_invalidates_reading_of_none(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    bad, _ = await _review(monkeypatch, tmp_path, tamper=True)
    rig = _Rig()
    rig.review_chain("cid-error", golden=False)
    rig.join_for("cid-error", bad)
    assert _join_state(rig.sink) == "error_only"

    row = _piece14(_floor(rig.sink))

    assert row.reading_state == "WORKING"
    assert "broken" not in row.text


async def test_error_join_started_after_piece_14_failed_invalidates_reading() -> None:
    rig = _Rig()
    _break_join(rig, "cid-broken")
    assert _join_state(rig.sink) == "broken"

    row = _piece14(_floor(rig.sink))

    assert (row.status, row.reading_state) == ("not_working", "NOT WORKING")
    assert "join J-cycle broken" in row.text


async def test_error_join_that_never_answers_invalidates_reading() -> None:
    rig = _Rig()
    # Piece 14 failed ten minutes before the fold and nothing under its id answered inside the deadline.
    rig.review_chain("cid-silent", golden=False)
    assert _join_state(rig.sink) == "broken"

    row = _piece14(_floor(rig.sink))

    assert row.status == "not_working"
    assert "J-cycle" in row.text


async def test_control_invalidates_reading_needs_the_join_listed_for_piece_14() -> None:
    rig = _Rig()
    _break_join(rig, "cid-broken")
    assert _join_state(rig.sink) == "broken"

    row = _piece14(_floor(rig.sink, listed=False))

    assert row.reading_state == "WORKING"
    assert "broken" not in row.text
