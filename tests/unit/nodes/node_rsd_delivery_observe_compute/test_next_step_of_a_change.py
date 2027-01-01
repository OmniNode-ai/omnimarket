# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The visible next-step checks of node_rsd_delivery_observe_compute (OMN-28839, AC1).

Twelve invented changes with the answer fixed beforehand, every paired case of
the agreed plan, and the closed list as the contract holds it. The frame is
unfilled on this branch, so each test that asks for an answer is red for that
one reason until the decision body exists.
"""

from __future__ import annotations

from omnimarket.models.rsd_delivery.model_evidence_after_merge import (
    UseReading,
    WorkerRevisionState,
)
from omnimarket.models.rsd_delivery.model_evidence_checks import (
    CheckVerdict,
    RedCause,
)
from omnimarket.models.rsd_delivery.model_evidence_identity import ChangeState
from omnimarket.models.rsd_delivery.model_evidence_readings import ReaderVerdict
from omnimarket.models.rsd_delivery.model_next_step import (
    AnswerKind,
    ExceptionStep,
    NamedException,
    NextStep,
    ObservationWord,
)
from omnimarket.work_ledger_bus.bus import node_contract

from .support import (
    EVEN_LATER,
    HEAD,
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
    use,
    worker,
)


def assert_answer(
    answer,
    *,
    kind: AnswerKind,
    observations: tuple[ObservationWord, ...],
    owner: str | None,
    step: NextStep | None = None,
    exception: NamedException | None = None,
    exception_step: ExceptionStep | None = None,
    refusal_reason: str | None = None,
    reason_word: str | None = None,
) -> None:
    """The answer is exactly one of the three kinds, with the planned shape."""
    step_of = answer.next_step
    assert step_of.kind == kind
    assert step_of.observations == tuple(observations)
    assert step_of.step == step
    assert step_of.exception == exception
    assert step_of.exception_step == exception_step
    assert step_of.owner == owner
    assert step_of.refusal_reason == refusal_reason
    if kind is AnswerKind.refusal:
        assert step_of.step is None
        assert step_of.exception is None
        assert step_of.reason == refusal_reason
    else:
        assert step_of.refusal_reason is None
        assert (step_of.step is None) == (kind is AnswerKind.exception)
        if exception is not None:
            assert exception_step is not None
    if reason_word is not None:
        assert reason_word in step_of.reason


OBS = ObservationWord


def test_next_step_of_a_change_01_draft_guard_red_holds_the_draft() -> None:
    """A draft whose only red is the draft guard is held, not repaired."""
    evidence = record(
        identity_part=identity(draft=True),
        checks_part=checks(
            total=2,
            passed=1,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("lint", cause=RedCause.draft_guard)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(OBS.reading_accepted,),
        exception=NamedException.draft_held,
        exception_step=ExceptionStep.hold_draft,
        owner=OWNER,
        reason_word="draft",
    )


def test_next_step_of_a_change_02_green_without_a_reader() -> None:
    """A ready green change with no reader row at the head is not green to us."""
    evidence = record(readings_part=readings(rows=[]))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(OBS.reading_missing,),
        exception=NamedException.reader_missing,
        exception_step=ExceptionStep.run_independent_reader,
        owner=OWNER,
    )


def test_next_step_of_a_change_03_refusal_then_acceptance_at_another_head() -> None:
    """A refusal at an older head is no refusal of this head; an acceptance there is no reading."""
    refused_then_missing = record(
        readings_part=readings(
            rows=[reader_row(READER, ReaderVerdict.refused, OLD_HEAD)]
        ),
    )
    assert_answer(
        ask(refused_then_missing),
        kind=AnswerKind.exception,
        observations=(OBS.reading_missing,),
        exception=NamedException.reader_missing,
        exception_step=ExceptionStep.run_independent_reader,
        owner=OWNER,
    )
    refused_then_accepted = record(
        readings_part=readings(
            rows=[
                reader_row(READER, ReaderVerdict.refused, OLD_HEAD),
                reader_row(READER, ReaderVerdict.accepted, HEAD),
            ]
        ),
    )
    assert_answer(
        ask(refused_then_accepted),
        kind=AnswerKind.observations,
        observations=(OBS.reading_accepted, OBS.check_green),
        step=NextStep.check_green,
        owner=OWNER,
    )


def test_next_step_of_a_change_04_merged_not_adopted() -> None:
    """A merged change whose worker runs another revision waits for adoption."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[
                worker(
                    state=WorkerRevisionState.read_other_revision,
                    revision=OLD_HEAD,
                )
            ],
            use_state=UseReading.none_yet,
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged,),
        step=NextStep.adoption,
        owner=WORKER,
    )


def test_next_step_of_a_change_05_reading_older_than_its_limit() -> None:
    """A source reading marked stale makes the record unread, whatever else it holds."""
    evidence = record(checks_part=checks(source=read("checks", stale=True)))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="stale",
    )


def test_next_step_of_a_change_06_pending_beside_a_red() -> None:
    """A still pending required check answers check_pending, also beside a red."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=1,
            failed=1,
            pending=1,
            verdict=CheckVerdict.pending,
            entries=[failing("unit-tests")],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_pending,),
        step=NextStep.check_pending,
        owner=OWNER,
    )


def test_next_step_of_a_change_07_red_test_result_names_the_check() -> None:
    """A proven test failure answers check_red for its check."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests", run="r7", attempt=2)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.check_red,
        owner=OWNER,
        reason_word="unit-tests",
    )


def test_next_step_of_a_change_08_incomplete_set_beside_a_red() -> None:
    """An incomplete required set answers source_unread, never a repair, beside a red."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests")],
            read_whole=False,
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="incomplete",
    )


def test_next_step_of_a_change_09_closed_without_a_merge() -> None:
    """A closed change without a merge is refused by name and never advances."""
    evidence = record(
        identity_part=identity(state=ChangeState.closed_without_merge),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.refusal,
        observations=(OBS.closed,),
        owner=None,
        refusal_reason="closed_without_merge",
    )


def test_next_step_of_a_change_10_merged_waiting_for_the_first_real_use() -> None:
    """A merged, adopted change with no real use yet waits for the first use."""
    evidence = merged_record()
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.first_use,
        owner=WORKER,
    )


def test_next_step_of_a_change_11_merged_verified_by_a_counting_use() -> None:
    """A merged, adopted change with a counting use is through."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[worker()],
            use_state=UseReading.read,
            uses=[use()],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.merged,
        owner=WORKER,
    )


def test_next_step_of_a_change_12_head_moves_between_the_readings() -> None:
    """A head that moved between the readings ends the request as head_disagrees."""
    evidence = record(identity_part=identity(head_after=OLD_HEAD))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.head_disagrees,
        exception_step=ExceptionStep.reread_at_new_head,
        owner=OWNER,
        reason_word="head",
    )


def test_next_step_of_a_change_13_two_reds_one_name_two_causes() -> None:
    """Two red summaries with one name: the real failure is repaired, the draft guard is not."""
    evidence = record(
        identity_part=identity(draft=True),
        checks_part=checks(
            total=3,
            passed=1,
            failed=2,
            verdict=CheckVerdict.red,
            entries=[
                failing("lint", run="r2", cause=RedCause.draft_guard),
                failing("lint", run="r3", cause=RedCause.test_result),
            ],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.check_red,
        owner=OWNER,
        reason_word="lint",
    )


def test_next_step_of_a_change_14_same_red_after_none_and_after_two_repairs() -> None:
    """The same red after none and after two repairs gives two different answers."""
    fresh = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests", run="r9")],
        ),
    )
    repaired_twice = record(
        history_part=history(repairs=2),
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests", run="r9")],
        ),
    )
    fresh_answer = ask(fresh)
    repaired_answer = ask(repaired_twice)
    for answer in (fresh_answer, repaired_answer):
        assert_answer(
            answer,
            kind=AnswerKind.observations,
            observations=(OBS.check_red,),
            step=NextStep.check_red,
            owner=OWNER,
        )
    assert fresh_answer.action_key != repaired_answer.action_key


def test_next_step_of_a_change_15_read_but_not_adopted_against_not_read() -> None:
    """A worker that runs another revision waits; a worker not read is adoption_unread."""
    not_read_worker = merged_record(
        after_merge_part=after_merge(
            workers=[worker(state=WorkerRevisionState.not_read, revision=None)],
            use_state=UseReading.not_read,
        ),
    )
    assert_answer(
        ask(not_read_worker),
        kind=AnswerKind.exception,
        observations=(OBS.merged,),
        exception=NamedException.adoption_unread,
        exception_step=ExceptionStep.reread_worker_revision,
        owner=WORKER,
    )


def test_next_step_of_a_change_16_two_owners() -> None:
    """Two owner candidates make the record unread, and no owner is invented."""
    evidence = record(people_part=people(owners=("lane-owner", "lane-other")))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=None,
        reason_word="owner",
    )


def test_next_step_of_a_change_17_a_refusal_beside_a_missing_reading() -> None:
    """An explicit refusal at this head outranks a missing reading on a ready change."""
    evidence = record(
        readings_part=readings(
            rows=[
                reader_row("lane-a", ReaderVerdict.accepted, HEAD),
                reader_row("lane-b", ReaderVerdict.refused, HEAD),
            ]
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(OBS.reading_refused,),
        exception=NamedException.reader_refused,
        exception_step=ExceptionStep.address_reader_refusal,
        owner=OWNER,
    )


def test_next_step_of_a_change_18_one_page_of_checks_missing() -> None:
    """One missing page makes the set incomplete and the record says so."""
    evidence = record(
        checks_part=checks(
            total=9,
            passed=9,
            verdict=CheckVerdict.green,
            read_whole=False,
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="incomplete",
    )


def test_next_step_of_a_change_19_an_unclassified_red_diagnoses_the_cause() -> None:
    """An unclassified red answers diagnose_cause, also beside a proven test result."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=1,
            failed=2,
            verdict=CheckVerdict.red,
            entries=[
                failing("unit-tests", run="r1"),
                failing("e2e-suite", run="r2", cause=None, red_outcome=None),
            ],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.diagnose_cause,
        owner=OWNER,
    )


def test_next_step_of_a_change_20_two_real_reds_in_both_orders() -> None:
    """Two real reds choose by name, run, attempt, whatever the order of the rows."""

    def with_entries(entries) -> object:
        return record(
            checks_part=checks(
                total=4,
                passed=2,
                failed=2,
                verdict=CheckVerdict.red,
                entries=entries,
            ),
        )

    first = with_entries(
        [failing("beta-suite", run="r5"), failing("alpha-suite", run="r9")]
    )
    second = with_entries(
        [failing("alpha-suite", run="r9"), failing("beta-suite", run="r5")]
    )
    for evidence in (first, second):
        assert_answer(
            ask(evidence),
            kind=AnswerKind.observations,
            observations=(OBS.check_red,),
            step=NextStep.check_red,
            owner=OWNER,
            reason_word="alpha-suite",
        )
    same_name = with_entries(
        [
            failing("alpha-suite", run="r9", attempt=2),
            failing("alpha-suite", run="r2", attempt=7),
        ]
    )
    assert_answer(
        ask(same_name),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.check_red,
        owner=OWNER,
        reason_word="r2",
    )


def test_next_step_of_a_change_21_a_use_attested_by_the_writer() -> None:
    """A use attested by the writer is no use, with worker, merge and job right."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[worker()],
            use_state=UseReading.read,
            uses=[use(attested_by=WRITER)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.first_use,
        owner=WORKER,
    )


def test_next_step_of_a_change_22_a_use_seen_before_the_latest_adoption() -> None:
    """A use observed before the worker's latest adoption does not count."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[worker(at=EVEN_LATER)],
            use_state=UseReading.read,
            uses=[use(at=EVEN_LATER)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.first_use,
        owner=WORKER,
    )


def test_next_step_of_a_change_23_a_use_attested_by_the_worker_itself() -> None:
    """A use attested by the worker itself is no use either."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[worker()],
            use_state=UseReading.read,
            uses=[use(attested_by=WORKER)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.first_use,
        owner=WORKER,
    )


def test_next_step_of_a_change_24_reader_equal_to_writer_or_worker() -> None:
    """A writer's or the worker's own reading is not independent."""
    by_writer = record(
        readings_part=readings(rows=[reader_row(WRITER, ReaderVerdict.accepted, HEAD)]),
    )
    assert_answer(
        ask(by_writer),
        kind=AnswerKind.exception,
        observations=(OBS.reading_missing,),
        exception=NamedException.reader_missing,
        exception_step=ExceptionStep.run_independent_reader,
        owner=OWNER,
    )
    by_worker = record(
        readings_part=readings(rows=[reader_row(WORKER, ReaderVerdict.accepted, HEAD)]),
        after_merge_part=after_merge(workers=[worker()]),
    )
    assert_answer(
        ask(by_worker),
        kind=AnswerKind.exception,
        observations=(OBS.reading_missing,),
        exception=NamedException.reader_missing,
        exception_step=ExceptionStep.run_independent_reader,
        owner=OWNER,
    )
    merged = merged_record(
        readings_part=readings(rows=[reader_row(WORKER, ReaderVerdict.accepted, HEAD)]),
    )
    assert_answer(
        ask(merged),
        kind=AnswerKind.observations,
        observations=(OBS.merged, OBS.adopted),
        step=NextStep.first_use,
        owner=WORKER,
    )


def test_next_step_of_a_change_25_an_acceptance_of_an_older_head_is_no_reading() -> (
    None
):
    """An accepted reader row at an older head does not read this head."""
    evidence = record(
        readings_part=readings(
            rows=[reader_row(READER, ReaderVerdict.accepted, OLD_HEAD)]
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(OBS.reading_missing,),
        exception=NamedException.reader_missing,
        exception_step=ExceptionStep.run_independent_reader,
        owner=OWNER,
    )


def test_next_step_of_a_change_26_a_merge_not_contained_in_the_worker() -> None:
    """A worker revision that does not contain the merge never answers adopted."""
    evidence = merged_record(
        after_merge_part=after_merge(
            workers=[
                worker(state=WorkerRevisionState.read, revision=OLD_HEAD),
            ],
            use_state=UseReading.read,
            uses=[use()],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.merged,),
        step=NextStep.adoption,
        owner=WORKER,
    )


def test_next_step_of_a_change_27_pending_is_never_green() -> None:
    """A pending required check is never read as green."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=3,
            pending=1,
            verdict=CheckVerdict.pending,
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_pending,),
        step=NextStep.check_pending,
        owner=OWNER,
    )


def test_next_step_of_a_change_28_total_zero_is_incomplete_never_green() -> None:
    """A total of zero is an incomplete set, never green (amendment N1)."""
    evidence = record(
        checks_part=checks(
            total=0,
            passed=0,
            failed=0,
            pending=0,
            verdict=CheckVerdict.green,
            read_whole=True,
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="incomplete",
    )


def test_next_step_of_a_change_29_counts_and_projection_disagree() -> None:
    """Counts that disagree with the head-bound verdict make the set incomplete."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=3,
            failed=0,
            pending=0,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests")],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="disagree",
    )


def test_next_step_of_a_change_30_a_stale_draft_run_asks_a_new_run() -> None:
    """A stale draft run asks for a new run, never a repair (correction of N1)."""
    evidence = record(
        checks_part=checks(
            total=2,
            passed=1,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("e2e-suite", cause=RedCause.stale_draft_run)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_pending,),
        step=NextStep.check_pending,
        owner=OWNER,
    )


def test_next_step_of_a_change_31_two_owners_of_the_next_step_never_answered() -> None:
    """No record answers two next steps: the answer is exactly one of the three kinds."""
    records = [
        record(),
        merged_record(),
        record(identity_part=identity(state=ChangeState.closed_without_merge)),
        record(
            checks_part=checks(
                total=3,
                passed=2,
                failed=1,
                verdict=CheckVerdict.red,
                entries=[failing("unit-tests")],
            )
        ),
        record(readings_part=readings(rows=[])),
    ]
    for evidence in records:
        answer = ask(evidence)
        kind = answer.next_step.kind
        assert kind in set(AnswerKind)
        if kind is AnswerKind.observations:
            assert answer.next_step.step is not None
            assert answer.next_step.exception is None
        elif kind is AnswerKind.exception:
            assert answer.next_step.exception is not None
            assert answer.next_step.exception_step is not None
            assert answer.next_step.step is None
        else:
            assert answer.next_step.refusal_reason
            assert answer.next_step.step is None
            assert answer.next_step.exception is None


def test_next_step_of_a_change_32_the_owner_is_never_invented() -> None:
    """The owner comes from the single claim, or is none; it is never invented."""
    unread_claim = record(people_part=people(source=not_read()))
    answer = ask(unread_claim)
    assert answer.next_step.kind is AnswerKind.exception
    assert answer.next_step.exception is NamedException.source_unread
    assert answer.next_step.owner is None


def test_next_step_of_a_change_33_the_closed_list_is_the_contract_table() -> None:
    """The contract's exception table is exactly the closed list and its steps."""
    steps = node_contract("node_rsd_delivery_observe_compute")["named_exceptions"][
        "steps"
    ]
    assert set(steps) == {member.value for member in NamedException}
    assert set(steps.values()) == {member.value for member in ExceptionStep}
    assert len(steps) == 8


def test_next_step_of_a_change_34_a_not_read_checks_page() -> None:
    """A checks page the source could not return is not handed on as empty."""
    evidence = record(
        checks_part=checks(
            total=0,
            passed=0,
            failed=0,
            pending=0,
            verdict=CheckVerdict.none,
            source=not_read(),
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="not_read",
    )


def test_next_step_of_a_change_35_a_not_read_reading_part() -> None:
    """A failed readings source is stored not_read and answered so, never empty."""
    evidence = record(readings_part=readings(source=not_read(), rows=[]))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="not_read",
    )


def test_next_step_of_a_change_36_a_not_read_proof() -> None:
    """A proof source that failed is unread, not a missing proof."""
    evidence = record(
        readings_part=readings(
            rows=[reader_row()],
            proof_answer=proof(source=not_read()),
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.source_unread,
        exception_step=ExceptionStep.reread_failed_source,
        owner=OWNER,
        reason_word="not_read",
    )


def test_next_step_of_a_change_37_a_proof_missing_at_this_head() -> None:
    """A proof answer that is missing or attests another head is proof_missing."""
    missing = record(
        readings_part=readings(rows=[reader_row()], proof_answer=proof(passed=None)),
    )
    assert_answer(
        ask(missing),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.proof_missing,
        exception_step=ExceptionStep.run_proof_at_head,
        owner=OWNER,
    )
    other_head = record(
        readings_part=readings(
            rows=[reader_row()],
            proof_answer=proof(head=OLD_HEAD),
        ),
    )
    assert_answer(
        ask(other_head),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.proof_missing,
        exception_step=ExceptionStep.run_proof_at_head,
        owner=OWNER,
    )


def test_next_step_of_a_change_38_a_draft_guard_red_on_a_ready_change() -> None:
    """A draft guard red on a ready change maps to nothing and is refused."""
    evidence = record(
        checks_part=checks(
            total=2,
            passed=1,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("lint", cause=RedCause.draft_guard)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.refusal,
        observations=(),
        owner=None,
        refusal_reason="draft_guard_red_on_ready_change",
    )


def test_next_step_of_a_change_39_two_head_sources_disagree() -> None:
    """Two head readings that disagree end the request as head_disagrees."""
    evidence = record(identity_part=identity(second_head=OLD_HEAD))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.head_disagrees,
        exception_step=ExceptionStep.reread_at_new_head,
        owner=OWNER,
        reason_word="head",
    )


def test_next_step_of_a_change_40_revisions_mixed() -> None:
    """A merge revision recorded for an open change is revisions mixed."""
    evidence = record(identity_part=identity(merge_revision=MERGE))
    assert_answer(
        ask(evidence),
        kind=AnswerKind.exception,
        observations=(),
        exception=NamedException.head_disagrees,
        exception_step=ExceptionStep.reread_at_new_head,
        owner=OWNER,
        reason_word="revision",
    )


def test_next_step_of_a_change_41_a_setup_error_with_a_junit_digest_is_unclassified() -> (
    None
):
    """A junit digest alone decides nothing: a setup error stays unclassified."""
    evidence = record(
        checks_part=checks(
            total=2,
            passed=1,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[
                failing(
                    "unit-tests",
                    digest_kind="junit",
                    red_outcome="SETUP_ERROR",
                )
            ],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.diagnose_cause,
        owner=OWNER,
    )


def test_next_step_of_a_change_42_a_record_without_the_outcome_is_unclassified() -> (
    None
):
    """A red-facts record without the typed outcome leaves the cause unclassified."""
    evidence = record(
        checks_part=checks(
            total=2,
            passed=1,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests", red_outcome=None)],
        ),
    )
    assert_answer(
        ask(evidence),
        kind=AnswerKind.observations,
        observations=(OBS.check_red,),
        step=NextStep.diagnose_cause,
        owner=OWNER,
    )


def test_next_step_of_a_change_43_an_unknown_history_never_answers_a_repair() -> None:
    """A first request has no history: no repair count is never zero repairs."""
    unknown = history(repairs=None, source=not_read())
    red = checks(
        passed=2,
        failed=1,
        verdict=CheckVerdict.red,
        entries=[failing("unit-tests")],
    )
    refused = readings(rows=[reader_row(verdict=ReaderVerdict.refused)])
    for evidence in (
        record(checks_part=red, history_part=unknown),
        record(readings_part=refused, history_part=unknown),
        record(checks_part=red, history_part=history(repairs=None)),
    ):
        answer = ask(evidence)
        assert answer.next_step.exception is NamedException.source_unread
        assert answer.next_step.step is None
        assert "history" in answer.next_step.reason
    green = ask(record(history_part=unknown))
    assert green.next_step.step is NextStep.check_green


def test_next_step_of_a_change_44_an_unclassified_cause_is_never_passed_over() -> None:
    """A red whose cause is the word unclassified asks for its cause, on a draft too."""
    red = checks(
        passed=2,
        failed=1,
        verdict=CheckVerdict.red,
        entries=[failing("unit-tests", cause=RedCause.unclassified)],
    )
    for draft in (True, False):
        answer = ask(record(identity_part=identity(draft=draft), checks_part=red))
        assert answer.next_step.step is NextStep.diagnose_cause
        assert answer.next_step.owner == OWNER
