# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The action-key checks of node_rsd_delivery_observe_compute (OMN-28839, AC4).

The key follows the stable facts only: asking the same evidence twice gives the
same key, and one changed fact gives another one. Reading times and request ids
never enter it. The frame is unfilled on this branch, so each test that asks for
a key is red for that one reason until the decision body exists.
"""

from __future__ import annotations

from omnimarket.models.rsd_delivery.model_evidence_after_merge import UseReading
from omnimarket.models.rsd_delivery.model_evidence_checks import CheckVerdict
from omnimarket.models.rsd_delivery.model_evidence_identity import ChangeState
from omnimarket.models.rsd_delivery.model_next_step import (
    AnswerKind,
    NamedException,
)

from .support import (
    EVEN_LATER,
    after_merge,
    ask,
    checks,
    failing,
    history,
    identity,
    merged_record,
    people,
    proof,
    read,
    reader_row,
    readings,
    record,
    use,
    worker,
)


def _shift_times(evidence, at):
    """The same record with every reading time moved, the facts untouched."""
    identity_part = evidence.identity
    people_part = evidence.people
    checks_part = evidence.checks
    readings_part = evidence.readings
    history_part = evidence.history
    return record(
        repo=evidence.repo,
        number=evidence.number,
        identity_part=identity_part.model_copy(
            update={
                "head_source_one": read(identity_part.head_source_one.value, at=at),
                "head_source_two": read(identity_part.head_source_two.value, at=at),
                "head_after": read(identity_part.head_after.value, at=at),
            }
        ),
        people_part=people_part.model_copy(
            update={"source": read(people_part.source.value, at=at)}
        ),
        checks_part=checks_part.model_copy(
            update={"source": read(checks_part.source.value, at=at)}
        ),
        readings_part=readings_part.model_copy(
            update={
                "source": read(readings_part.source.value, at=at),
                "proof": proof(
                    passed=readings_part.proof.passed,
                    head=readings_part.proof.head,
                    source=read(readings_part.proof.source.value, at=at),
                ),
            }
        ),
        history_part=history_part.model_copy(
            update={
                "source": read(history_part.source.value, at=at),
                "repairs": history_part.repairs,
            }
        ),
        after_merge_part=after_merge(
            workers=[worker(at=at)],
            use_state=UseReading.none_yet,
            uses=[],
        ),
    )


def test_action_key_follows_the_facts_01_the_same_evidence_twice_at_two_times() -> None:
    """Asking the same evidence twice at two times gives the same action key."""
    evidence = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests", run="r4")],
        ),
    )
    later = _shift_times(evidence, EVEN_LATER)
    first = ask(evidence, request_id="req-1")
    second = ask(later, request_id="req-2")
    assert first.next_step.step is not None
    assert first.action_key == second.action_key


def test_action_key_follows_the_facts_02_a_request_id_never_enters_the_key() -> None:
    """Two request ids over one evidence record give one key."""
    evidence = record()
    assert (
        ask(evidence, request_id="req-1").action_key
        == ask(evidence, request_id="req-2").action_key
    )


def test_action_key_follows_the_facts_03_a_reading_time_never_enters_the_key() -> None:
    """Reading times never enter the key; the same facts keep one key."""
    evidence = record()
    assert (
        ask(evidence).action_key == ask(_shift_times(evidence, EVEN_LATER)).action_key
    )


def test_action_key_follows_the_facts_04_the_repair_count_changes_the_key() -> None:
    """The same red after none and after two repairs gives two keys."""
    red = checks(
        total=3,
        passed=2,
        failed=1,
        verdict=CheckVerdict.red,
        entries=[failing("unit-tests")],
    )
    fresh = ask(record(checks_part=red, history_part=history(repairs=0)))
    repaired = ask(record(checks_part=red, history_part=history(repairs=2)))
    assert fresh.action_key != repaired.action_key


def test_action_key_follows_the_facts_05_the_chosen_check_changes_the_key() -> None:
    """Another failing check gives another key."""
    alpha = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("alpha-suite")],
        ),
    )
    beta = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("beta-suite")],
        ),
    )
    assert ask(alpha).action_key != ask(beta).action_key


def test_action_key_follows_the_facts_06_the_step_changes_the_key() -> None:
    """Another step over the same change gives another key."""
    green = record()
    red = record(
        checks_part=checks(
            total=3,
            passed=2,
            failed=1,
            verdict=CheckVerdict.red,
            entries=[failing("unit-tests")],
        ),
    )
    green_answer = ask(green)
    red_answer = ask(red)
    assert green_answer.next_step.kind is AnswerKind.observations
    assert green_answer.action_key != red_answer.action_key


def test_action_key_follows_the_facts_07_the_owner_changes_the_key() -> None:
    """Another owner of the same step gives another key."""
    first = record(people_part=people(owners=("lane-owner",)))
    second = record(people_part=people(owners=("lane-other",)))
    assert ask(first).action_key != ask(second).action_key


def test_action_key_follows_the_facts_08_the_merge_revision_changes_the_key() -> None:
    """Another merge revision on the merged path gives another key."""
    merged_one = record(
        identity_part=identity(state=ChangeState.merged, merge_revision="d" * 40),
        after_merge_part=after_merge(
            workers=[worker(revision="d" * 40)], use_state=UseReading.read
        ),
    )
    merged_two = record(
        identity_part=identity(state=ChangeState.merged, merge_revision="b" * 40),
        after_merge_part=after_merge(
            workers=[worker(revision="b" * 40)], use_state=UseReading.read
        ),
    )
    assert ask(merged_one).action_key != ask(merged_two).action_key


def test_action_key_follows_the_facts_09_the_rows_never_enter_the_key() -> None:
    """The order of the reader rows and the use rows never enter the key."""
    one = record(
        readings_part=readings(rows=[reader_row("lane-a"), reader_row("lane-b")]),
    )
    two = record(
        readings_part=readings(rows=[reader_row("lane-b"), reader_row("lane-a")]),
    )
    assert ask(one).action_key == ask(two).action_key
    unused_use = merged_record(
        after_merge_part=after_merge(
            workers=[worker()],
            use_state=UseReading.read,
            uses=[use(attested_by="lane-writer")],
        ),
    )
    no_use = merged_record(
        after_merge_part=after_merge(
            workers=[worker()],
            use_state=UseReading.none_yet,
            uses=[],
        ),
    )
    assert ask(unused_use).action_key == ask(no_use).action_key


def test_action_key_follows_the_facts_10_a_merge_on_an_open_change_enters_the_key() -> (
    None
):
    """A merge revision recorded for an open change is a contradiction and still keys."""
    one = record(identity_part=identity(merge_revision="d" * 40))
    two = record(identity_part=identity(merge_revision="b" * 40))
    assert ask(one).next_step.exception is NamedException.head_disagrees
    assert ask(one).action_key != ask(two).action_key
