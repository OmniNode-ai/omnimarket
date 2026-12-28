# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""start_look names_the_difference: unknown and doubled labels, and a smaller part with and without its proof."""

from __future__ import annotations

from uuid import uuid4

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look import (
    HandlerStartLook,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    ModelStartLookAcceptance,
    ModelStartLookInput,
    ModelStartLookRow,
)

pytestmark = pytest.mark.unit

HEAD = "a" * 40
OLD = "b" * 40
TICKET_TEXT = "\n".join(f"- [ ] AC{n}: criterion {n}" for n in (1, 2, 3))


def accepted(
    label: str,
    head: str = HEAD,
    changed: bool | None = None,
    by: str = "reader-lane",
) -> ModelStartLookAcceptance:
    return ModelStartLookAcceptance(
        label=label,
        accepted_by=by,
        accepted_head=head,
        covered_changed_since=changed,
    )


def look(**over: object) -> ModelStartLookRow:
    fields: dict[str, object] = {
        "invocation_id": uuid4(),
        "lane": "job-lane",
        "ticket": "OMN-1",
        "run_id": "run-1",
        "attempt": 1,
        "original_submission": "proves: AC1, AC2, AC3",
        "original_order": ("AC1", "AC2", "AC3"),
        "continued": True,
        "continued_head": HEAD,
        "contract_labels": ("AC1", "AC2", "AC3"),
        "claimed_labels": ("AC1", "AC2", "AC3"),
        "pending_additions": (),
        "ticket_text": TICKET_TEXT,
        "ticket_revision": "2026-01-01T00:00:00Z",
    }
    fields.update(over)
    claimed = fields["claimed_labels"]
    assert isinstance(claimed, tuple)
    words = f"invented job\nproves: {', '.join(claimed)}\n"
    additions = fields["pending_additions"]
    assert isinstance(additions, tuple)
    words += "".join(f"appends-criterion: {label}\n" for label in additions)
    fields["job_text"] = words.encode()
    return HandlerStartLook().handle(ModelStartLookInput.model_validate(fields))


def verdicts(row: ModelStartLookRow) -> set[tuple[str, str, tuple[str, ...]]]:
    return {
        (f.question, f.verdict, f.labels) for f in row.findings if f.verdict != "agrees"
    }


def test_start_look_names_the_difference_equal_claim_is_clean() -> None:
    row = look()
    assert (row.answer, verdicts(row)) == ("clean", set())


def test_start_look_names_the_difference_repair_with_proof_is_clean() -> None:
    """A repair of one refused criterion of a longer accepted list."""
    row = look(
        claimed_labels=("AC2",),
        repair_declared=True,
        acceptances=(accepted("AC1"), accepted("AC3", OLD, changed=False)),
    )
    assert (row.answer, verdicts(row)) == ("clean", set())


@pytest.mark.parametrize(
    "acceptances",
    [
        None,
        (accepted("AC1"),),
        (accepted("AC1"), accepted("AC3", OLD, changed=True)),
        (accepted("AC1"), accepted("AC3", OLD, changed=None)),
        (accepted("AC1"), accepted("AC3", by="job-lane")),
    ],
    ids=["none-held", "one-missing", "older-head-changed", "older-head-unread", "own"],
)
def test_start_look_names_the_difference_repair_without_proof_is_not_judged(
    acceptances: tuple[ModelStartLookAcceptance, ...] | None,
) -> None:
    row = look(claimed_labels=("AC2",), repair_declared=True, acceptances=acceptances)
    assert row.answer == "not_judged"
    ((question, verdict, labels),) = verdicts(row)
    assert (question, verdict) == ("difference", "not_judged")
    assert "AC3" in labels
    assert "AC2" not in labels


def test_start_look_names_the_difference_part_without_declared_repair() -> None:
    row = look(claimed_labels=("AC2",), acceptances=(accepted("AC1"), accepted("AC3")))
    assert row.answer == "named"
    assert verdicts(row) == {("difference", "contradiction", ("AC1", "AC3"))}


def test_start_look_names_the_difference_foreign_label_beside_a_good_part() -> None:
    row = look(
        claimed_labels=("AC2", "AC9"),
        repair_declared=True,
        acceptances=(accepted("AC1"), accepted("AC3")),
    )
    assert row.answer == "named"
    assert verdicts(row) == {
        ("difference", "contradiction", ("AC9",)),
        ("unknown_label", "contradiction", ("AC9",)),
    }


def test_start_look_names_the_difference_foreign_label_without_contract() -> None:
    """A label the ticket does not have is named although the contract list is not held."""
    row = look(claimed_labels=("AC1", "AC9"), contract_labels=None, continued_head=None)
    assert row.answer == "named"
    assert ("unknown_label", "contradiction", ("AC9",)) in verdicts(row)


def test_start_look_names_the_difference_doubled_label() -> None:
    row = look(ticket_text=TICKET_TEXT + "\n- [ ] AC2: other words")
    assert row.answer == "named"
    assert ("duplicate_label", "contradiction", ("AC2",)) in verdicts(row)


def test_start_look_names_the_difference_pending_addition_is_not_a_catch() -> None:
    row = look(
        claimed_labels=("AC1", "AC2", "AC3", "AC4"),
        pending_additions=("AC4",),
    )
    assert row.answer == "pending"
    assert {v for _, v, _ in verdicts(row)} == {"pending"}


def test_start_look_names_the_difference_first_job_against_its_order() -> None:
    """A job that continues nothing is compared with what the submission ordered."""
    row = look(
        continued=False,
        continued_head=None,
        contract_labels=None,
        claimed_labels=("AC1", "AC2"),
    )
    assert verdicts(row) == {("difference", "contradiction", ("AC3",))}


def test_start_look_names_the_difference_continued_without_head_is_not_judged() -> None:
    row = look(continued_head=None, contract_labels=None)
    assert row.answer == "not_judged"
    assert verdicts(row) == {("difference", "not_judged", ())}
