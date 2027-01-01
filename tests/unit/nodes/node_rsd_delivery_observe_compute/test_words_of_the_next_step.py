# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The checks of the cut next-step decision (OMN-28849, AC1).

The table, the order and the three adapters are decided by the contract and are
tested here with stand-in words. The seven word rules are asked directly; their
frames are unfilled on this branch, so each of those checks is red for that one
reason until a body is placed. Every expected word was written from the agreed
rule texts before any body existed.
"""

from __future__ import annotations

import copy
from datetime import timedelta
from itertools import pairwise
from uuid import UUID

import pytest

from omnimarket.models.rsd_delivery.model_evidence_after_merge import (
    UseOutcome,
    UseReading,
    WorkerRevisionState,
)
from omnimarket.models.rsd_delivery.model_evidence_checks import (
    CheckVerdict,
    RedCause,
)
from omnimarket.models.rsd_delivery.model_evidence_identity import ChangeState
from omnimarket.models.rsd_delivery.model_evidence_readings import ReaderVerdict
from omnimarket.models.rsd_delivery.model_evidence_record import ModelEvidenceRecord
from omnimarket.models.rsd_delivery.model_evidence_standing_orders import (
    ModelStandingOrders,
    StandingOrderKind,
)
from omnimarket.models.rsd_delivery.model_next_step import (
    AnswerKind,
    ExceptionStep,
    NamedException,
    NextStep,
    ObservationWord,
)
from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    ModelRed,
    ModelReplacement,
    ModelRsdDeliveryReducerRequest,
)
from omnimarket.models.rsd_delivery.model_step_words import (
    ChecksWord,
    IdentityWord,
    OrdersWord,
    ReadingsWord,
    StateWord,
    StepName,
    WordKind,
)
from omnimarket.nodes.node_rsd_delivery_observe_compute.handlers import (
    handler_rsd_delivery_observe_compute as h,
)
from omnimarket.nodes.node_rsd_delivery_reducer.handlers.handler_rsd_delivery_reducer import (
    reduce_delivery,
)
from omnimarket.work_ledger_bus.bus import node_contract

from .support import (
    AT,
    EVEN_LATER,
    HEAD,
    LATER,
    MERGE,
    OLD_HEAD,
    OWNER,
    READER,
    WORKER,
    WRITER,
    after_merge,
    ask,
    checks,
    failing,
    history,
    identity,
    merged_record,
    not_read,
    people,
    proof,
    read,
    reader_row,
    readings,
    record,
    standing_order,
    standing_orders,
    use,
    worker,
)

NODE = "node_rsd_delivery_observe_compute"

#: A row that takes its reason from the deciding order, not from the contract.
ORDER_TEXT = "the text of the deciding order"

#: word: kind, observations, step or exception, owner, reason. Written apart from the contract.
TABLE: dict[str, tuple[str, str, str, str, str]] = {
    "heads_differ": (
        "exception",
        "",
        "head_disagrees",
        "claim",
        "the head readings name several revisions",
    ),
    "merge_revision_mismatch": (
        "exception",
        "",
        "head_disagrees",
        "claim",
        "the head state and the merge revision disagree",
    ),
    "head_unread": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the head source is not_read",
    ),
    "claim_unread": (
        "exception",
        "",
        "source_unread",
        "none",
        "the people claim is not_read",
    ),
    "readings_unread": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the readings source is not_read",
    ),
    "proof_unread": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the proof source is not_read",
    ),
    "reading_stale": ("exception", "", "source_unread", "claim", "a reading is stale"),
    "ticket_not_single": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the title does not name exactly one ticket",
    ),
    "owner_ambiguous": (
        "exception",
        "",
        "source_unread",
        "none",
        "the claim names more than one owner",
    ),
    "orders_unread": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the standing orders are not_read",
    ),
    "held_by_order": ("exception", "", "draft_held", "claim", ORDER_TEXT),
    "key_needed": ("exception", "merged", "adoption_unread", "none", ORDER_TEXT),
    "closed": ("refusal", "closed", "", "none", "closed_without_merge"),
    "worker_count": ("refusal", "merged", "", "none", "worker_count_not_one"),
    "worker_unread": (
        "exception",
        "merged",
        "adoption_unread",
        "worker",
        "the adoption by the worker is not_read",
    ),
    "not_adopted": (
        "observations",
        "merged",
        "adoption",
        "worker",
        "the worker does not run the merge revision yet",
    ),
    "use_unread": (
        "exception",
        "merged adopted",
        "first_use_unread",
        "worker",
        "the real use is not_read or not provable",
    ),
    "use_missing": (
        "observations",
        "merged adopted",
        "first_use",
        "worker",
        "no real use of the merge counts yet",
    ),
    "used": (
        "observations",
        "merged adopted",
        "merged",
        "worker",
        "merged, adopted and used",
    ),
    "pending": (
        "observations",
        "check_pending",
        "check_pending",
        "claim",
        "a required check is pending",
    ),
    "checks_unread": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the checks source is not_read",
    ),
    "checks_incomplete": (
        "exception",
        "",
        "source_unread",
        "claim",
        "the required checks are incomplete or verdict and counts disagree",
    ),
    "cause_unclassified": (
        "observations",
        "check_red",
        "diagnose_cause",
        "claim",
        "the cause of a failing check is not classified",
    ),
    "history_unknown": (
        "exception",
        "",
        "source_unread",
        "claim",
        "a test failed and the history of repairs is unknown",
    ),
    "test_failure": (
        "observations",
        "check_red",
        "check_red",
        "claim",
        "the check {name} failed in run {run} attempt {attempt}",
    ),
    "rerun_needed": (
        "observations",
        "check_pending",
        "check_pending",
        "claim",
        "a failing check needs a new run",
    ),
    "guard_on_ready": ("refusal", "", "", "none", "draft_guard_red_on_ready_change"),
    "refused_history_unknown": (
        "exception",
        "",
        "source_unread",
        "claim",
        "a reader refused this head and the history of repairs is unknown",
    ),
    "refused": (
        "exception",
        "reading_refused",
        "reader_refused",
        "claim",
        "a reader refused this head",
    ),
    "writer_unknown": (
        "exception",
        "",
        "source_unread",
        "claim",
        "a reader accepted this head and no writer lane is recorded",
    ),
    "missing": (
        "exception",
        "reading_missing",
        "reader_missing",
        "claim",
        "no independent reader accepted this head",
    ),
    "proof_missing": (
        "exception",
        "",
        "proof_missing",
        "claim",
        "no passed proof stands at this head",
    ),
    "held": (
        "exception",
        "reading_accepted",
        "draft_held",
        "claim",
        "complete and still a draft",
    ),
    "green": (
        "observations",
        "reading_accepted check_green",
        "check_green",
        "claim",
        "green, read and proven at one head",
    ),
}
GOES_ON = {"passes", "no_order", "open", "settled"}
OWNER_NONE_LINE = "owner: none, to be named by the merge owner"


def contract() -> dict:
    return copy.deepcopy(node_contract(NODE))


def row_of(data: dict, word: str) -> dict:
    return next(row for row in data["step_words"] if row["word"] == word)


def words_of(**over: str) -> dict[StepName, str]:
    words = {
        StepName.identity: "passes",
        StepName.orders: "no_order",
        StepName.state: "open",
        StepName.checks: "settled",
        StepName.readings: "green",
    }
    words.update({StepName(k): v for k, v in over.items()})
    return words


def test_words_of_the_next_step_table_is_the_agreed_table() -> None:
    table = h.step_table()
    assert {
        w for w, row in table.rows.items() if row.kind is WordKind.goes_on
    } == GOES_ON
    held = {
        word: (
            row.kind.value,
            " ".join(o.value for o in row.observations),
            (row.step or row.exception or "") and str(row.step or row.exception),
            row.owner.value,
            ORDER_TEXT if row.reason_from_order else row.reason,
        )
        for word, row in table.rows.items()
        if row.kind is not WordKind.goes_on
    }
    assert held == TABLE
    assert table.owner_none_line == OWNER_NONE_LINE
    assert [name.value for name in table.order] == [
        "identity",
        "orders",
        "state",
        "checks",
        "readings",
    ]


def test_words_of_the_next_step_every_word_has_exactly_one_row() -> None:
    enums = (IdentityWord, OrdersWord, StateWord, ChecksWord, ReadingsWord)
    words = [word.value for enum in enums for word in enum]
    assert sorted(words) == sorted(row["word"] for row in contract()["step_words"])


@pytest.mark.parametrize("word", [*sorted(TABLE), *sorted(GOES_ON)])
def test_words_of_the_next_step_a_word_without_a_row_is_refused(word: str) -> None:
    data = contract()
    data["step_words"] = [row for row in data["step_words"] if row["word"] != word]
    with pytest.raises(ValueError, match="without a row"):
        h.load_step_table(data)


def test_words_of_the_next_step_a_row_without_a_word_is_refused() -> None:
    data = contract()
    data["step_words"].append({"word": "invented", "kind": "continue"})
    with pytest.raises(ValueError, match="without a word"):
        h.load_step_table(data)


def test_words_of_the_next_step_two_rows_for_one_word_are_refused() -> None:
    data = contract()
    data["step_words"].append(dict(row_of(data, "green")))
    with pytest.raises(ValueError, match="two rows"):
        h.load_step_table(data)


@pytest.mark.parametrize(
    "left_out", ["identity", "orders", "state", "checks", "readings"]
)
def test_words_of_the_next_step_an_order_leaving_a_decision_out_is_refused(
    left_out: str,
) -> None:
    data = contract()
    data["step_order"] = [name for name in data["step_order"] if name != left_out]
    with pytest.raises(ValueError, match="leaves a decision out"):
        h.load_step_table(data)


def test_words_of_the_next_step_an_exception_without_a_step_is_refused() -> None:
    data = contract()
    del data["named_exceptions"]["steps"]["draft_held"]
    with pytest.raises(ValueError, match="without a step"):
        h.load_step_table(data)


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        (words_of(), "green"),
        (
            words_of(identity="heads_differ", state="closed", checks="pending"),
            "heads_differ",
        ),
        (
            words_of(state="not_adopted", checks="pending", readings="refused"),
            "not_adopted",
        ),
        (words_of(state="used", checks="checks_incomplete"), "used"),
        (words_of(checks="pending", readings="refused"), "pending"),
        (words_of(readings="held"), "held"),
    ],
)
def test_words_of_the_next_step_the_first_stopping_word_is_answered(
    words: dict[StepName, str], expected: str
) -> None:
    assert h.choose_word(h.step_table(), words).word == expected


def test_words_of_the_next_step_a_changed_order_changes_the_answer() -> None:
    data = contract()
    data["step_order"] = ["identity", "orders", "checks", "state", "readings"]
    words = words_of(state="not_adopted", checks="pending")
    assert h.choose_word(h.load_step_table(data), words).word == "pending"
    assert h.choose_word(h.step_table(), words).word == "not_adopted"


@pytest.mark.parametrize(
    ("claim", "owner"),
    [
        (people(), OWNER),
        (people(owners=(OWNER, "  ")), OWNER),
        (people(source=not_read()), None),
        (people(owners=()), None),
        (people(owners=("   ",)), None),
        (people(owners=(OWNER, "lane-other")), None),
        (people(owners=(OWNER, OWNER)), OWNER),
        (people(source=read(None)), OWNER),
    ],
)
def test_words_of_the_next_step_the_owner_of_a_claim(claim, owner: str | None) -> None:
    assert h.claim_owner(claim) == owner


@pytest.mark.parametrize(
    "claim",
    [
        people(source=not_read()),
        people(owners=("   ",)),
        people(owners=(OWNER, "lane-other")),
    ],
)
def test_words_of_the_next_step_no_owner_from_a_bad_claim_under_heads_differ(
    claim,
) -> None:
    table = h.step_table()
    step = h.render_step(
        table.rows["heads_differ"],
        table=table,
        people=claim,
        after_merge=after_merge(),
        named_check=None,
    )
    assert step.exception is NamedException.head_disagrees
    assert step.owner is None


@pytest.mark.parametrize("word", sorted(TABLE))
def test_words_of_the_next_step_each_row_renders_one_whole_answer(word: str) -> None:
    table = h.step_table()
    kind, observations, name, owner, reason = TABLE[word]
    step = h.render_step(
        table.rows[word],
        table=table,
        people=people(),
        after_merge=after_merge(workers=[worker()]),
        named_check=failing("unit-tests", run="r4"),
        order=standing_order(text=ORDER_TEXT),
    )
    assert step.kind is AnswerKind(kind)
    assert step.observations == tuple(ObservationWord(o) for o in observations.split())
    assert step.step == (NextStep(name) if kind == "observations" else None)
    assert step.exception == (NamedException(name) if kind == "exception" else None)
    steps = contract()["named_exceptions"]["steps"]
    assert step.exception_step == (
        ExceptionStep(steps[name]) if kind == "exception" else None
    )
    assert step.owner == {"claim": OWNER, "worker": WORKER, "none": None}[owner]
    expected = reason.format(name="unit-tests", run="r4", attempt=1)
    assert step.reason == expected
    assert step.refusal_reason == (expected if kind == "refusal" else None)


def test_words_of_the_next_step_a_blank_worker_is_no_owner() -> None:
    table = h.step_table()
    step = h.render_step(
        table.rows["worker_unread"],
        table=table,
        people=people(),
        after_merge=after_merge(workers=[worker(worker_name="  ")]),
        named_check=None,
    )
    assert step.owner is None


def test_words_of_the_next_step_one_of_two_workers_is_no_owner() -> None:
    table = h.step_table()
    step = h.render_step(
        table.rows["worker_unread"],
        table=table,
        people=people(),
        after_merge=after_merge(workers=[worker(), worker(worker_name="other-worker")]),
        named_check=None,
    )
    assert step.owner is None


def test_words_of_the_next_step_the_handler_wires_the_seven(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, dict] = {}

    def stand_in(name: str, value: object):
        def decide(**facts: object) -> object:
            seen[name] = facts
            return value

        monkeypatch.setattr(h, name, decide)

    named = failing("unit-tests")
    stand_in("identity_word", IdentityWord.passes)
    stand_in("orders_word", OrdersWord.no_order)
    stand_in("state_word", StateWord.open)
    stand_in("checks_word", ChecksWord.test_failure)
    stand_in("readings_word", ReadingsWord.green)
    stand_in("named_check", named)
    stand_in("action_key", "a-key")
    evidence = record(after_merge_part=after_merge(workers=[worker()]))
    answer = ask(evidence)
    assert answer.next_step.step is NextStep.check_red
    assert answer.action_key == "a-key"
    assert seen["checks_word"]["head"] == HEAD
    assert seen["readings_word"]["writer"] == WRITER
    assert seen["readings_word"]["workers"] == (WORKER,)
    assert seen["action_key"]["named_check"] == named
    assert seen["action_key"]["step"] == answer.next_step
    ask(record(identity_part=identity(second_head=OLD_HEAD)))
    assert seen["named_check"]["head"] == ""


def reducer_after(repairs: int):
    """The delivery reducer over that many repaired failures and one more red."""
    correlation = UUID(int=1)
    heads = [str(n) * 40 for n in range(1, repairs + 2)]
    events: list = []

    def add(model, head: str, **fields: object) -> None:
        number = len(events)
        events.append(
            model(
                subject="example/factory#51/OMN-1",
                event_id=f"e{number}",
                parent=f"e{number - 1}" if number else None,
                correlation_id=correlation,
                observed_at=AT + timedelta(minutes=number),
                head_sha=head,
                source="checks-page",
                actor=WRITER,
                reason="seen",
                **fields,
            )
        )

    for old, new in pairwise(heads):
        add(ModelRed, old, kind="check_red", failed_check="unit-tests")
        add(ModelReplacement, old, kind="head_replaced", new_head=new)
    add(ModelRed, heads[-1], kind="check_red", failed_check="unit-tests")
    return reduce_delivery(
        ModelRsdDeliveryReducerRequest(
            correlation_id=correlation,
            evidence_mode="simulation",
            repo="example/factory",
            pr=51,
            ticket="OMN-1",
            head_sha=heads[0],
            command_prefix=("run",),
            declared_command=("run", "job"),
            contract_source="contract",
            repair_limit=2,
            independent_reader=READER,
            head_writers=(WRITER,),
            repair_history="from_start",
            history_source="contract",
            events=tuple(events),
        )
    )


def test_words_of_the_next_step_the_reducer_answers_0_and_2_repairs_apart() -> None:
    none_yet, twice = reducer_after(0), reducer_after(2)
    assert (none_yet.repairs, twice.repairs) == (0, 2)
    assert none_yet != twice


# The word rules, asked directly. Each is red while its frame is unfilled.


def ask_identity(evidence) -> IdentityWord:
    return h.identity_word(
        identity=evidence.identity,
        people=evidence.people,
        readings=evidence.readings,
        checks=evidence.checks,
        history=evidence.history,
    )


@pytest.mark.parametrize(
    ("evidence", "word"),
    [
        (record(), "passes"),
        (
            record(
                identity_part=identity(head_after=OLD_HEAD),
                people_part=people(source=not_read()),
            ),
            "heads_differ",
        ),
        (
            record(identity_part=identity(merge_revision=MERGE)),
            "merge_revision_mismatch",
        ),
        (
            record(
                identity_part=identity(state=ChangeState.merged, merge_revision="  ")
            ),
            "merge_revision_mismatch",
        ),
        (record(identity_part=identity(head="  ")), "head_unread"),
        (record(people_part=people(source=not_read())), "claim_unread"),
        (
            record(
                identity_part=identity().model_copy(
                    update={
                        "head_source_one": not_read().model_copy(update={"value": HEAD})
                    }
                )
            ),
            "head_unread",
        ),
        (record(readings_part=readings(source=not_read())), "readings_unread"),
        (
            record(readings_part=readings(proof_answer=proof(source=not_read()))),
            "proof_unread",
        ),
        (
            record(history_part=history(source=read("history", stale=True))),
            "reading_stale",
        ),
        (
            record(identity_part=identity(ticket=("OMN-1", "OMN-2"))),
            "ticket_not_single",
        ),
        (record(people_part=people(owners=("  ",))), "passes"),
        (record(people_part=people(writer=" ")), "passes"),
        (
            record(
                checks_part=checks(source=not_read()),
                history_part=history(source=not_read()),
            ),
            "passes",
        ),
    ],
)
def test_words_of_the_next_step_identity_word(evidence, word: str) -> None:
    assert ask_identity(evidence) == IdentityWord(word)


def ask_state(evidence) -> StateWord:
    return h.state_word(
        identity=evidence.identity,
        people=evidence.people,
        after_merge=evidence.after_merge,
    )


def merged_with(
    uses=(), use_state=UseReading.read, expected_job="job-7", **worker_fields
):
    return merged_record(
        after_merge_part=after_merge(
            workers=[worker(**worker_fields)],
            use_state=use_state,
            uses=uses,
            expected_job=expected_job,
        )
    )


@pytest.mark.parametrize(
    ("evidence", "word"),
    [
        (record(), "open"),
        (
            record(identity_part=identity(state=ChangeState.closed_without_merge)),
            "closed",
        ),
        (merged_record(after_merge_part=after_merge()), "worker_count"),
        (merged_with(worker_name=" "), "worker_unread"),
        (merged_with(state=WorkerRevisionState.not_read), "worker_unread"),
        (merged_with(revision="  "), "worker_unread"),
        (merged_with(state=WorkerRevisionState.read_other_revision), "worker_unread"),
        (merged_with(contains_merge=False), "worker_unread"),
        (merged_with(revision=OLD_HEAD), "not_adopted"),
        (merged_with(contains_merge=None), "use_missing"),
        (merged_with(revision=OLD_HEAD, contains_merge=None), "worker_unread"),
        (merged_with(revision="a" * 40, contains_merge=True), "use_missing"),
        (merged_with(use_state=UseReading.not_read), "use_unread"),
        (merged_with(adopted_at=None), "use_unread"),
        (merged_with(expected_job=" "), "use_unread"),
        (merged_with(uses=[use()]), "used"),
        (merged_with(uses=[use()], use_state=UseReading.none_yet), "use_missing"),
        (merged_with(uses=[use(job="job-8")]), "use_missing"),
        (merged_with(uses=[use(worker_name="worker-other")]), "use_missing"),
        (merged_with(uses=[use(merge=OLD_HEAD)]), "use_missing"),
        (merged_with(uses=[use(outcome=UseOutcome.not_qualifying)]), "use_missing"),
        (merged_with(uses=[use(at=LATER)]), "use_missing"),
        (merged_with(uses=[use(attested_by=WRITER)]), "use_missing"),
        (merged_with(uses=[use(attested_by=WORKER)]), "use_missing"),
        (merged_with(uses=[use(attested_by=" ")]), "use_missing"),
        (
            merged_with(
                uses=[use()], at=EVEN_LATER + timedelta(hours=1), adopted_at=LATER
            ),
            "used",
        ),
    ],
)
def test_words_of_the_next_step_state_word(evidence, word: str) -> None:
    assert ask_state(evidence) == StateWord(word)


def red(*entries, failed: int | None = None, **over):
    count = len(entries) if failed is None else failed
    fields = {
        "total": 3,
        "passed": 3 - count,
        "failed": count,
        "verdict": CheckVerdict.red,
        "entries": entries,
    }
    fields.update(over)
    return checks(**fields)


@pytest.mark.parametrize(
    ("checks_part", "history_part", "draft", "word"),
    [
        (checks(), history(), False, "settled"),
        (red(failing("a"), pending=1), history(), False, "pending"),
        (checks(source=not_read()), history(), False, "checks_unread"),
        (checks(read_whole=False), history(), False, "checks_incomplete"),
        (checks(total=0, passed=0), history(), False, "checks_incomplete"),
        (checks(passed=2), history(), False, "checks_incomplete"),
        (checks(verdict=CheckVerdict.red), history(), False, "checks_incomplete"),
        (
            red(failing("a"), failing("a"), failed=1),
            history(),
            False,
            "checks_incomplete",
        ),
        (
            red(failing("a"), failing("a"), failed=2),
            history(),
            False,
            "checks_incomplete",
        ),
        (red(failing(" ")), history(), False, "checks_incomplete"),
        (red(failing("a", attempt=0)), history(), False, "checks_incomplete"),
        (red(failing("a", cause=None)), history(), False, "cause_unclassified"),
        (red(failing("a", head=OLD_HEAD)), history(), False, "cause_unclassified"),
        (
            red(failing("a", facts_job="other-job")),
            history(),
            False,
            "cause_unclassified",
        ),
        (
            red(failing("a", facts_head=OLD_HEAD)),
            history(),
            False,
            "cause_unclassified",
        ),
        (red(failing("a")), history(repairs=None), False, "history_unknown"),
        (red(failing("a")), history(), False, "test_failure"),
        (
            red(failing("a", cause=RedCause.stale_draft_run)),
            history(),
            False,
            "rerun_needed",
        ),
        (red(failing("a", cause=RedCause.draft_guard)), history(), True, "settled"),
        (
            red(failing("a", cause=RedCause.draft_guard)),
            history(),
            False,
            "guard_on_ready",
        ),
    ],
)
def test_words_of_the_next_step_checks_word(
    checks_part, history_part, draft: bool, word: str
) -> None:
    answered = h.checks_word(
        checks=checks_part, history=history_part, head=HEAD, draft=draft
    )
    assert answered == ChecksWord(word)


@pytest.mark.parametrize(
    ("rows", "proof_answer", "history_part", "draft", "word"),
    [
        ([reader_row()], proof(), history(), False, "green"),
        ([reader_row()], proof(), history(), True, "held"),
        (
            [reader_row(), reader_row(WRITER, ReaderVerdict.refused)],
            proof(),
            history(),
            False,
            "refused",
        ),
        (
            [reader_row(verdict=ReaderVerdict.refused)],
            proof(),
            history(repairs=None),
            False,
            "refused_history_unknown",
        ),
        (
            [reader_row(verdict=ReaderVerdict.refused, head=OLD_HEAD)],
            proof(),
            history(),
            False,
            "missing",
        ),
        ([reader_row(WRITER)], proof(), history(), False, "missing"),
        ([reader_row(WORKER)], proof(), history(), False, "missing"),
        ([reader_row("  ")], proof(), history(), False, "missing"),
        ([reader_row()], proof(passed=False), history(), True, "proof_missing"),
        ([reader_row()], proof(head=OLD_HEAD), history(), False, "proof_missing"),
    ],
)
def test_words_of_the_next_step_readings_word(
    rows, proof_answer, history_part, draft: bool, word: str
) -> None:
    answered = h.readings_word(
        readings=readings(rows=rows, proof_answer=proof_answer),
        history=history_part,
        head=HEAD,
        writer=WRITER,
        workers=(WORKER,),
        draft=draft,
    )
    assert answered == ReadingsWord(word)


@pytest.mark.parametrize(
    ("entries", "chosen"),
    [
        ([failing("b"), failing("a")], 1),
        ([failing("a", run="r2"), failing("a", run="r1")], 1),
        ([failing("a", attempt=2), failing("a", attempt=1)], 1),
        ([failing("a", attempt=1), failing("a", attempt=None)], 1),
        ([failing("a", run=None), failing("b")], 1),
        ([failing("a", job=" "), failing("b")], 1),
        ([failing("a", head=OLD_HEAD, facts_head=HEAD), failing("b")], 1),
        ([failing("a", facts_head=OLD_HEAD), failing("b")], 1),
        ([failing("a", source_name=None), failing("b")], 1),
        ([failing("a", red_outcome="SETUP_ERROR"), failing("b")], 1),
        ([failing("a", cause=RedCause.draft_guard), failing("b")], 1),
        ([failing("a", cause=RedCause.draft_guard)], None),
    ],
)
def test_words_of_the_next_step_named_check(entries, chosen: int | None) -> None:
    expected = None if chosen is None else entries[chosen]
    for ordered in (entries, entries[::-1]):
        answered = h.named_check(checks=red(*ordered), head=HEAD)
        assert answered == expected


def test_words_of_the_next_step_action_key_of_a_fixed_input() -> None:
    table = h.step_table()
    named = failing("unit-tests", run="r4")
    step = h.render_step(
        table.rows["test_failure"],
        table=table,
        people=people(),
        after_merge=after_merge(),
        named_check=named,
    )
    key = h.action_key(step=step, evidence=record(), named_check=named, order_fact=None)
    assert key == "308d0cc04ca159563fb59c2b3701eb7b691c24ec780b665f5776954c50d1d843"


def test_words_of_the_next_step_action_key_of_0_and_2_repairs_differs() -> None:
    keys = []
    for reduced in (reducer_after(0), reducer_after(2)):
        evidence = record(
            checks_part=red(failing("unit-tests")),
            history_part=history(repairs=reduced.repairs),
        )
        keys.append(ask(evidence).action_key)
    assert keys[0] != keys[1]


def rendered(word: str, claim):
    table = h.step_table()
    return h.render_step(
        table.rows[word],
        table=table,
        people=claim,
        after_merge=after_merge(workers=[worker()]),
        named_check=None,
    )


@pytest.mark.parametrize("claim", [people(owners=()), people(source=not_read())])
def test_words_of_the_next_step_a_missing_owner_is_printed_with_the_reason(
    claim,
) -> None:
    step = rendered("held", claim)
    assert step.owner is None
    assert step.reason == f"complete and still a draft; {OWNER_NONE_LINE}"


@pytest.mark.parametrize(
    ("word", "claim"),
    [
        ("held", people()),
        ("used", people(owners=())),
        ("claim_unread", people(owners=())),
    ],
)
def test_words_of_the_next_step_the_owner_line_stands_only_for_a_missing_claim_owner(
    word: str, claim
) -> None:
    assert OWNER_NONE_LINE not in rendered(word, claim).reason


def merged_evidence(**over):
    parts = {
        "after_merge_part": after_merge(workers=[worker()], use_state=UseReading.read)
    }
    parts.update(over)
    return merged_record(**parts)


def closed_evidence(**over):
    return record(
        identity_part=identity(state=ChangeState.closed_without_merge), **over
    )


#: The claim, the readings or the proof, unread or stale.
OLD_SOURCES = {
    "claim_unread": {"people_part": people(source=not_read())},
    "claim_stale": {"people_part": people(source=read("claimed", stale=True))},
    "readings_unread": {"readings_part": readings(source=not_read())},
    "readings_stale": {"readings_part": readings(source=read("rows", stale=True))},
    "proof_unread": {"readings_part": readings(proof_answer=proof(source=not_read()))},
    "proof_stale": {
        "readings_part": readings(proof_answer=proof(source=read("proof", stale=True)))
    },
}


@pytest.mark.parametrize("name", sorted(OLD_SOURCES))
@pytest.mark.parametrize("ended", [merged_evidence, closed_evidence])
def test_words_of_the_next_step_an_ended_change_needs_no_claim(name, ended) -> None:
    assert ask_identity(ended(**OLD_SOURCES[name])) is IdentityWord.passes


@pytest.mark.parametrize("ended", [merged_evidence, closed_evidence])
@pytest.mark.parametrize(
    "claim",
    [people(owners=()), people(owners=(OWNER, "lane-other")), people(writer=None)],
)
def test_words_of_the_next_step_an_ended_change_asks_no_owner_and_no_writer(
    claim, ended
) -> None:
    assert ask_identity(ended(people_part=claim)) is IdentityWord.passes


@pytest.mark.parametrize("ended", [merged_evidence, closed_evidence])
@pytest.mark.parametrize(
    ("over", "word"),
    [
        (
            {
                "identity": {
                    "head_after": read(HEAD, stale=True),
                }
            },
            "reading_stale",
        ),
        ({"checks_part": checks(stale=True)}, "reading_stale"),
        (
            {"history_part": history(source=read("history", stale=True))},
            "reading_stale",
        ),
        (
            {"identity": {"ticket_candidates": ("OMN-1", "OMN-2")}},
            "ticket_not_single",
        ),
    ],
)
def test_words_of_the_next_step_what_still_stops_an_ended_change(
    over, word: str, ended
) -> None:
    fields = dict(over)
    changed = fields.pop("identity", {})
    evidence = ended(**fields)
    evidence = evidence.model_copy(
        update={"identity": evidence.identity.model_copy(update=changed)}
    )
    assert ask_identity(evidence) is IdentityWord(word)


@pytest.mark.parametrize(
    ("evidence", "word"),
    [
        (record(people_part=people(source=read(None))), "passes"),
        (record(readings_part=readings(source=read(None))), "passes"),
        (
            record(readings_part=readings(proof_answer=proof(source=read(None)))),
            "passes",
        ),
        (record(people_part=people(owners=())), "passes"),
        (record(people_part=people(writer=None)), "passes"),
        (record(people_part=people(owners=(OWNER, OWNER))), "passes"),
        (record(people_part=people(source=not_read(), owners=())), "claim_unread"),
        (
            record(people_part=people(owners=(OWNER, "lane-other"))),
            "owner_ambiguous",
        ),
    ],
)
def test_words_of_the_next_step_read_and_empty_is_read(evidence, word: str) -> None:
    assert ask_identity(evidence) is IdentityWord(word)


@pytest.mark.parametrize(
    ("claim", "uses", "word"),
    [
        (people(source=not_read()), [use()], "use_unread"),
        (people(source=read("claimed", stale=True)), [use()], "use_unread"),
        (people(writer=None), [use()], "use_unread"),
        (people(writer=" "), [use(attested_by=WORKER)], "use_unread"),
        (people(source=not_read(), writer=None), [use()], "use_unread"),
        (people(source=not_read()), [], "use_missing"),
        (people(source=read("claimed", stale=True)), [], "use_missing"),
        (people(writer=None), [], "use_missing"),
        (people(source=read(None)), [use()], "used"),
        (people(owners=()), [use()], "used"),
    ],
)
def test_words_of_the_next_step_an_old_writer_name_is_no_proof(
    claim, uses, word: str
) -> None:
    evidence = merged_evidence(
        people_part=claim,
        after_merge_part=after_merge(
            workers=[worker()], use_state=UseReading.read, uses=uses
        ),
    )
    assert ask_state(evidence) is StateWord(word)


@pytest.mark.parametrize("name", ["readings_unread", "proof_stale"])
def test_words_of_the_next_step_a_use_counts_beside_old_readings(name: str) -> None:
    evidence = merged_evidence(
        after_merge_part=after_merge(
            workers=[worker()], use_state=UseReading.read, uses=[use()]
        ),
        **OLD_SOURCES[name],
    )
    assert ask_state(evidence) is StateWord.used


@pytest.mark.parametrize(
    ("rows", "writer", "word"),
    [
        ([reader_row()], "", "writer_unknown"),
        ([reader_row()], "  ", "writer_unknown"),
        ([reader_row(WORKER), reader_row()], "", "writer_unknown"),
        ([reader_row(WORKER)], "", "missing"),
        ([reader_row("  ")], "", "missing"),
        ([reader_row(head=OLD_HEAD)], "", "missing"),
        ([], "", "missing"),
        ([reader_row(), reader_row("lane-b", ReaderVerdict.refused)], "", "refused"),
        ([reader_row(WORKER)], WRITER, "missing"),
    ],
)
def test_words_of_the_next_step_the_writer_is_asked_where_a_reader_accepts(
    rows, writer: str, word: str
) -> None:
    answered = h.readings_word(
        readings=readings(rows=rows),
        history=history(),
        head=HEAD,
        writer=writer,
        workers=(WORKER,),
        draft=False,
    )
    assert answered is ReadingsWord(word)


# Amendment N5: the standing orders. The records and the adapters are asked directly; a case that
# needs a decision word is red while its frame is unfilled.

STAY = StandingOrderKind.stay_draft
KEY = StandingOrderKind.needs_key


def orders_of(*orders, **over):
    return standing_orders(orders, **over)


def drafted(*orders, **over):
    """An open draft that is otherwise complete, under these orders."""
    return record(
        identity_part=identity(draft=True), orders_part=orders_of(*orders), **over
    )


def merged_under(*orders, workers=(), **over):
    """A merged change under these orders, with these recorded workers."""
    return merged_record(
        after_merge_part=after_merge(workers=workers),
        orders_part=orders_of(*orders),
        **over,
    )


def unread_worker(name: str = WORKER):
    return worker(worker_name=name, state=WorkerRevisionState.not_read, revision=None)


def both_ways(first, second):
    return [(first, second), (second, first)]


@pytest.mark.parametrize(
    ("first", "second"),
    both_ways(
        standing_order(source_id="o-1"),
        standing_order(source_id="o-1", source_revision="2", revoked=True),
    ),
)
def test_words_of_the_next_step_n5_one_identity_twice_is_refused(first, second) -> None:
    with pytest.raises(ValueError, match="two rows with one source_id"):
        standing_orders((first, second))


def test_words_of_the_next_step_n5_two_equal_rows_are_refused() -> None:
    with pytest.raises(ValueError, match="two rows with one source_id"):
        standing_orders((standing_order(), standing_order()))


def test_words_of_the_next_step_n5_a_source_and_its_list_agree() -> None:
    with pytest.raises(ValueError, match="not read"):
        ModelStandingOrders(source=not_read(), orders=())
    with pytest.raises(ValueError, match="gives its orders"):
        ModelStandingOrders(source=read("orders"), orders=None)
    assert standing_orders(source=not_read()).orders is None
    assert standing_orders().orders == ()


@pytest.mark.parametrize("field", ["text", "source_id", "source_revision"])
@pytest.mark.parametrize("empty", ["", "  "])
def test_words_of_the_next_step_n5_an_empty_name_is_refused(field, empty) -> None:
    with pytest.raises(ValueError, match="empty"):
        standing_order(**{field: empty})


@pytest.mark.parametrize("over", [{"repo": "example/other"}, {"number": 52}])
def test_words_of_the_next_step_n5_an_order_of_another_change_is_refused(over) -> None:
    with pytest.raises(ValueError, match="another change"):
        record(orders_part=orders_of(standing_order(**over)))


def test_words_of_the_next_step_n5_a_record_without_orders_is_refused() -> None:
    data = record().model_dump()
    del data["standing_orders"]
    with pytest.raises(ValueError, match="standing_orders"):
        ModelEvidenceRecord.model_validate(data)


@pytest.mark.parametrize(
    ("first", "second"),
    both_ways(
        standing_order(source_id="o-b", given_at=LATER, revoked=True),
        standing_order(source_id="o-a", given_at=AT),
    ),
)
def test_words_of_the_next_step_n5_a_revoked_order_leaves_the_independent_one(
    first, second
) -> None:
    assert h.standing(orders_of(first, second), STAY).source_id == "o-a"


@pytest.mark.parametrize(
    ("first", "second"),
    both_ways(
        standing_order(source_id="o-1", text="one"),
        standing_order(source_id="o-2", text="two"),
    ),
)
def test_words_of_the_next_step_n5_one_moment_is_decided_by_the_identity(
    first, second
) -> None:
    assert h.standing(orders_of(first, second), STAY).source_id == "o-2"


def test_words_of_the_next_step_n5_the_later_order_decides() -> None:
    held = orders_of(
        standing_order(source_id="o-9", given_at=AT),
        standing_order(source_id="o-1", given_at=LATER),
    )
    assert h.standing(held, STAY).source_id == "o-1"


@pytest.mark.parametrize(
    "orders",
    [
        orders_of(),
        orders_of(standing_order(revoked=True)),
        orders_of(standing_order(kind=KEY)),
        orders_of(standing_order(), source=read("orders", stale=True)),
        orders_of(source=not_read()),
    ],
    ids=["empty", "revoked", "other-kind", "stale", "not-read"],
)
def test_words_of_the_next_step_n5_no_order_of_the_kind_stands(orders) -> None:
    assert h.standing(orders, STAY) is None


@pytest.mark.parametrize(
    ("orders", "was_read"),
    [
        (orders_of(), True),
        (orders_of(source=read("orders", stale=True)), False),
        (orders_of(source=not_read()), False),
    ],
)
def test_words_of_the_next_step_n5_a_source_that_counts(orders, was_read) -> None:
    assert h.source_read(orders) is was_read


@pytest.mark.parametrize(
    ("workers", "was_read"),
    [
        ((), False),
        ((unread_worker(), unread_worker("other-worker")), False),
        ((worker(state=WorkerRevisionState.not_read),), False),
        ((worker(revision="  ", contains_merge=None),), False),
        ((worker(revision=None),), False),
        ((worker(contains_merge=False),), True),
        ((worker(worker_name="  "),), True),
        ((unread_worker(), worker(worker_name="other-worker")), True),
        (
            (worker(state=WorkerRevisionState.read_other_revision, revision=OLD_HEAD),),
            True,
        ),
    ],
)
def test_words_of_the_next_step_n5_a_worker_revision_that_was_read(
    workers, was_read
) -> None:
    assert h.worker_revision_read(after_merge(workers=workers)) is was_read


def test_words_of_the_next_step_n5_the_order_fact_is_data_of_one_row() -> None:
    table = h.step_table()
    order = standing_order(text="stop\x1fhere ü")
    fact = h.order_fact_of(table.rows["held_by_order"], order)
    assert fact == '["stay_draft","stop\\u001fhere \\u00fc"]'
    assert h.order_fact_of(table.rows["held"], order) is None
    assert h.order_fact_of(table.rows["orders_unread"], order) is None


@pytest.mark.parametrize(
    "change", [{}, {"reason": "a reason", "reason_from_order": True}]
)
def test_words_of_the_next_step_n5_a_stopping_row_has_one_reason(change) -> None:
    data = contract()
    row = row_of(data, "held_by_order")
    del row["reason_from_order"]
    row.update(change)
    with pytest.raises(ValueError, match="exactly one"):
        h.load_step_table(data)


def test_words_of_the_next_step_n5_a_text_is_never_formatted() -> None:
    table = h.step_table()
    step = h.render_step(
        table.rows["held_by_order"],
        table=table,
        people=people(),
        after_merge=after_merge(),
        named_check=failing("unit-tests", run="r4"),
        order=standing_order(text="wait {run} {other}"),
    )
    assert step.reason == "wait {run} {other}"
    assert step.refusal_reason is None


def test_words_of_the_next_step_n5_a_row_of_an_order_needs_one() -> None:
    table = h.step_table()
    with pytest.raises(ValueError, match="none stands"):
        h.render_step(
            table.rows["key_needed"],
            table=table,
            people=people(),
            after_merge=after_merge(),
            named_check=None,
        )


@pytest.mark.parametrize(
    ("word", "deciding"), [("held_by_order", "stay"), ("key_needed", "key")]
)
def test_words_of_the_next_step_n5_reason_and_key_take_one_order(
    monkeypatch: pytest.MonkeyPatch, word: str, deciding: str
) -> None:
    seen: dict[str, dict] = {}

    def stand_in(name: str, value: object):
        def decide(**facts: object) -> object:
            seen[name] = facts
            return value

        monkeypatch.setattr(h, name, decide)

    stand_in("identity_word", IdentityWord.passes)
    stand_in("orders_word", OrdersWord(word))
    stand_in("state_word", StateWord.open)
    stand_in("checks_word", ChecksWord.settled)
    stand_in("readings_word", ReadingsWord.green)
    stand_in("named_check", None)
    stand_in("action_key", "a-key")
    stay = standing_order(source_id="s", text="stay")
    key = standing_order(source_id="k", kind=KEY, text="key")
    answer = ask(
        record(
            identity_part=identity(draft=True),
            after_merge_part=after_merge(workers=[unread_worker()]),
            orders_part=orders_of(stay, key),
        )
    )
    chosen = {"stay": stay, "key": key}[deciding]
    assert answer.next_step.reason.split(";")[0] == chosen.text
    assert seen["action_key"]["order_fact"] == (
        f'["{chosen.kind.value}","{chosen.text}"]'
    )
    assert seen["orders_word"] == {
        "state": ChangeState.open,
        "draft": True,
        "source_read": True,
        "stay_draft": True,
        "needs_key": True,
        "worker_revision_read": False,
    }


def test_words_of_the_next_step_n5_a_stale_source_keeps_no_key_order() -> None:
    word = h.orders_word(
        state=ChangeState.merged,
        draft=False,
        source_read=False,
        stay_draft=False,
        needs_key=True,
        worker_revision_read=False,
    )
    assert word == "no_order"


def answered(evidence):
    step = ask(evidence).next_step
    return step.exception, step.step, step.reason


STAY_ORDER = standing_order(text="stay a draft")
KEY_ORDER = standing_order(source_id="k-1", kind=KEY, text="a worker needs a key")


@pytest.mark.parametrize(
    ("evidence", "exception", "reason"),
    [
        (
            drafted(STAY_ORDER),
            NamedException.draft_held,
            "stay a draft",
        ),
        (
            merged_under(
                KEY_ORDER, workers=[unread_worker(), unread_worker("other-worker")]
            ),
            NamedException.adoption_unread,
            "a worker needs a key",
        ),
        (
            merged_under(KEY_ORDER),
            NamedException.adoption_unread,
            "a worker needs a key",
        ),
        (
            merged_under(KEY_ORDER, workers=[unread_worker()]),
            NamedException.adoption_unread,
            "a worker needs a key",
        ),
    ],
    ids=["held", "two-unread-workers", "no-worker", "one-unread-worker"],
)
def test_words_of_the_next_step_n5_an_order_answers(
    evidence, exception, reason
) -> None:
    step = ask(evidence).next_step
    assert (step.exception, step.reason) == (exception, reason)


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [
        (
            merged_under(
                KEY_ORDER, workers=[unread_worker(), worker(worker_name="other")]
            ),
            "worker_count_not_one",
        ),
        (
            merged_under(
                KEY_ORDER,
                workers=[
                    worker(
                        state=WorkerRevisionState.read_other_revision, revision=MERGE
                    )
                ],
            ),
            "the adoption by the worker is not_read",
        ),
        (
            merged_under(KEY_ORDER, workers=[worker(contains_merge=False)]),
            "the adoption by the worker is not_read",
        ),
        (
            merged_under(KEY_ORDER, workers=[worker(worker_name="  ")]),
            "the adoption by the worker is not_read",
        ),
    ],
    ids=[
        "one-read-one-unread",
        "read-other-revision",
        "contradictory-containment",
        "blank-name",
    ],
)
def test_words_of_the_next_step_n5_a_read_revision_leaves_the_old_words(
    evidence, reason: str
) -> None:
    assert ask(evidence).next_step.reason == reason


@pytest.mark.parametrize(
    ("with_order", "without"),
    [
        (drafted(KEY_ORDER), drafted()),
        (
            record(orders_part=orders_of(STAY_ORDER)),
            record(),
        ),
        (
            merged_under(STAY_ORDER, workers=[worker()]),
            merged_under(workers=[worker()]),
        ),
        (drafted(standing_order(revoked=True)), drafted()),
        (
            merged_record(
                orders_part=orders_of(KEY_ORDER, source=read("orders", stale=True))
            ),
            merged_record(),
        ),
    ],
    ids=[
        "key-on-a-draft",
        "stay-on-ready",
        "stay-on-merged",
        "revoked-alone",
        "stale-on-merged",
    ],
)
def test_words_of_the_next_step_n5_an_order_that_changes_nothing(
    with_order, without
) -> None:
    one, two = ask(with_order), ask(without)
    assert (one.next_step, one.action_key) == (two.next_step, two.action_key)


def test_words_of_the_next_step_n5_read_and_empty_is_not_not_read_on_a_draft() -> None:
    unread = record(
        identity_part=identity(draft=True),
        orders_part=orders_of(source=not_read()),
    )
    assert answered(unread) == (
        NamedException.source_unread,
        None,
        "the standing orders are not_read",
    )
    assert answered(drafted())[2] == "complete and still a draft"


def test_words_of_the_next_step_n5_a_stale_list_on_a_draft_is_unread() -> None:
    stale = record(
        identity_part=identity(draft=True),
        orders_part=orders_of(STAY_ORDER, source=read("orders", stale=True)),
    )
    assert answered(stale)[2] == "the standing orders are not_read"


@pytest.mark.parametrize("text", ["wait {run} {other}", "hold_draft check_red"])
def test_words_of_the_next_step_n5_the_text_of_a_draft_hold_is_data(text: str) -> None:
    evidence = drafted(
        standing_order(text=text), checks_part=red(failing("unit-tests"))
    )
    result = ask(evidence)
    assert result.next_step.exception is NamedException.draft_held
    assert result.next_step.step is None
    assert result.next_step.reason == text
    table = h.step_table()
    step = h.render_step(
        table.rows["held_by_order"],
        table=table,
        people=evidence.people,
        after_merge=evidence.after_merge,
        named_check=None,
        order=evidence.standing_orders.orders[0],
    )
    fact = f'["stay_draft","{text}"]'
    assert result.action_key == h.action_key(
        step=step, evidence=evidence, named_check=failing("unit-tests"), order_fact=fact
    )


@pytest.mark.parametrize(
    ("first", "second"),
    both_ways(
        standing_order(source_id="o-1", text="one"),
        standing_order(source_id="o-2", text="two"),
    ),
)
def test_words_of_the_next_step_n5_one_moment_answers_one_way(first, second) -> None:
    result = ask(drafted(first, second))
    assert result.next_step.reason == "two"
    assert result.action_key == ask(drafted(second, first)).action_key


def key_of(*orders, source=None) -> str:
    over = {} if source is None else {"source": source}
    return ask(
        record(
            identity_part=identity(draft=True),
            orders_part=standing_orders(orders, **over),
        )
    ).action_key


def test_words_of_the_next_step_n5_a_reading_time_keeps_the_key() -> None:
    assert key_of(STAY_ORDER) == key_of(
        STAY_ORDER, source=read("orders", at=EVEN_LATER)
    )


def test_words_of_the_next_step_n5_a_changed_letter_changes_the_key() -> None:
    assert key_of(standing_order(text="stay a draft")) != key_of(
        standing_order(text="stay a drafs")
    )


def test_words_of_the_next_step_n5_kind_and_text_are_not_swapped() -> None:
    one = key_of(
        standing_order(text="a"), standing_order(source_id="o-2", kind=KEY, text="b")
    )
    two = key_of(
        standing_order(text="b"), standing_order(source_id="o-2", kind=KEY, text="a")
    )
    assert one != two


def test_words_of_the_next_step_n5_the_order_joins_the_key_as_the_last_fact() -> None:
    table = h.step_table()
    step = h.render_step(
        table.rows["test_failure"],
        table=table,
        people=people(),
        after_merge=after_merge(),
        named_check=failing("unit-tests", run="r4"),
    )
    named = failing("unit-tests", run="r4")
    plain = h.action_key(
        step=step, evidence=record(), named_check=named, order_fact=None
    )
    with_fact = h.action_key(
        step=step, evidence=record(), named_check=named, order_fact='["stay_draft","a"]'
    )
    assert plain == "308d0cc04ca159563fb59c2b3701eb7b691c24ec780b665f5776954c50d1d843"
    assert with_fact != plain
