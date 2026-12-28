# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refusal for a missing or different field of the assignment names the field.

What is shown here is the row's side only: the facts the mark keeps and the facts a reporting run carries. The
start request that would carry them is not part of this node.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.nodes.node_placer_row_reducer.placer_row_builders import (
    FACTS,
    assignment,
    decide,
    event,
    granted,
    marked,
    row,
    run,
)

_FIELDS = list(FACTS)
_OTHER: dict[str, Any] = {
    "repository": "example/other",
    "commit": "b" * 40,
    "brief_digest": "brief-2",
    "ticket": "OMN-2",
    "arm": "control",
    "criteria": ["AC1"],
    "host": "host-b",
}


def _mark(facts: dict[str, Any] | None) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "holder": "placer-one",
        "lease_number": 3,
        "grant_id": "grant-5",
        "assignment_digest": "digest-5",
    }
    if facts is not None:
        fields["facts"] = facts
    return event("marked", **fields)


def _marked_with_facts(**change: Any) -> dict[str, Any]:
    return marked(assignment=assignment(facts=FACTS)) | change


def _consume(facts: dict[str, Any] | None, **change: Any) -> dict[str, Any]:
    reported = run(**change) if facts is None else run(facts=facts, **change)
    return event("consume_asked", holder="placer-one", lease="live", run=reported)


def _refused(
    line: dict[str, Any], change: dict[str, Any], reason: str, field: str | None
) -> None:
    got = decide(line, change)
    assert (got["reason"], got["field"]) == (reason, field)
    assert got["row"] == line
    assert got["intents"] == []


def test_placer_start_once_assignment_is_exact_the_mark_keeps_every_field_and_consumes() -> (
    None
):
    got = decide(row(), _mark(FACTS))
    assert got["reason"] == "applied"
    assert got["row"]["assignment"]["facts"] == FACTS
    consumed = decide(got["row"], _consume(FACTS))
    assert (consumed["reason"], consumed["field"]) == ("applied", None)


@pytest.mark.parametrize("field", _FIELDS)
def test_placer_start_once_assignment_is_exact_a_mark_without_a_field_is_refused(
    field: str,
) -> None:
    facts = {name: value for name, value in FACTS.items() if name != field}
    _refused(row(), _mark(facts), "invalid_event", field)


@pytest.mark.parametrize("field", _FIELDS)
def test_placer_start_once_assignment_is_exact_a_consume_without_a_field_is_refused(
    field: str,
) -> None:
    facts = {name: value for name, value in FACTS.items() if name != field}
    _refused(_marked_with_facts(), _consume(facts), "invalid_event", field)


@pytest.mark.parametrize("field", _FIELDS)
def test_placer_start_once_assignment_is_exact_a_consume_with_another_value_is_refused(
    field: str,
) -> None:
    facts = FACTS | {field: _OTHER[field]}
    _refused(_marked_with_facts(), _consume(facts), "wrong_identity", field)


def test_placer_start_once_assignment_is_exact_a_consume_without_any_facts_is_refused() -> (
    None
):
    _refused(_marked_with_facts(), _consume(None), "invalid_event", "repository")


def test_placer_start_once_assignment_is_exact_another_attempt_is_stale_and_named_first() -> (
    None
):
    change = _consume(FACTS | {"commit": "b" * 40}, attempt=2)
    _refused(_marked_with_facts(), change, "stale", "attempt")


def test_placer_start_once_assignment_is_exact_the_first_different_field_is_named() -> (
    None
):
    facts = FACTS | {"commit": "b" * 40, "host": "host-b"}
    _refused(_marked_with_facts(), _consume(facts), "wrong_identity", "commit")


def test_placer_start_once_assignment_is_exact_a_different_field_outranks_a_used_authority() -> (
    None
):
    line = _marked_with_facts(consumed=True)
    change = _consume(FACTS | {"host": "host-b"})
    _refused(line, change, "wrong_identity", "host")


def test_placer_start_once_assignment_is_exact_an_ended_lease_starts_nothing() -> None:
    change = event(
        "consume_asked", holder="placer-one", lease="ended", run=run(facts=FACTS)
    )
    _refused(_marked_with_facts(), change, "lease_ended", None)


def test_placer_start_once_assignment_is_exact_a_receipt_of_another_commit_is_refused() -> (
    None
):
    line = granted(assignment=assignment(facts=FACTS))
    receipt = event(
        "receipt_read",
        provenance="target_receipt",
        holder="placer-one",
        lease_number=3,
        lease="live",
        run=run(facts=FACTS | {"commit": "b" * 40}),
        outcome="ok",
        slot="taken",
    )
    _refused(line, receipt, "wrong_identity", "commit")


@pytest.mark.parametrize(
    ("field", "empty"),
    [(name, [] if name == "criteria" else "") for name in FACTS],
)
def test_placer_start_once_assignment_is_exact_an_empty_field_is_missing(
    field: str, empty: str | list[str]
) -> None:
    _refused(row(), _mark(FACTS | {field: empty}), "invalid_event", field)
