# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Refused readings, named readers and writers, blocked handoffs and unknown history."""

import json
from typing import Any

import pytest

from omnimarket.models.rsd_delivery.model_rsd_delivery_reducer_request import (
    ModelReadingAccepted,
    ModelReadingRefused,
    ModelRsdDeliveryReducerRequest,
)

from .support import load, project
from .test_guards import (
    COMPLETE,
    FAILED,
    GREEN,
    INCONCLUSIVE,
    NEW_B,
    PENDING,
    READ_A,
    READING_MISSING,
    READING_REFUSED,
    RED,
    REDUCER_CONTRACT,
    SHORT,
    WRITERS,
    B,
    fold,
)

pytestmark = pytest.mark.unit

REASON = READING_REFUSED["reason"]
BLOCKED_NO_CONTROL = {"verdict": "BLOCKED", "control_failed": False}


def decide(rows: list[dict[str, Any]], **overrides: Any) -> Any:
    """The orchestrator's answer for the same chain the reducer folds."""
    events = []
    head = "a" * 40
    for i, row in enumerate(rows):
        events.append(
            {
                "correlation_id": "09826cd3-3353-4b9a-a816-ab1b8ae47047",
                "subject": "example/project#2/EX-2",
                "event_id": str(i),
                "parent": str(i - 1) if i else None,
                "observed_at": f"2026-01-02T00:{i:02d}:00Z",
                "head_sha": head,
                "actor": "ci",
                "source": f"fixture://{i}",
                "reason": "synthetic event",
                **row,
            }
        )
        head = row.get("new_head", head)
    data = load("repair")
    data.pop("work", None)
    data["delivery"] = {
        "evidence_mode": "simulation",
        "repo": "example/project",
        "ticket": "EX-2",
        "pr": 2,
        "head_sha": "a" * 40,
        "command_prefix": ["uv", "run"],
        "declared_command": ["uv", "run", "pytest"],
        "contract_source": "fixture://contract",
        "repair_limit": 3,
        "correlation_id": "09826cd3-3353-4b9a-a816-ab1b8ae47047",
        "independent_reader": "reader",
        "events": events,
        **WRITERS,
        **COMPLETE,
        **overrides,
    }
    return project(data)


def test_a_refused_reading_survives_a_rerun_and_counts_its_repair() -> None:
    chain = [READING_REFUSED, PENDING, GREEN, NEW_B, RED]
    result = decide(chain, repair_limit=1)
    assert result.repairs == 1
    assert result.next_action.command == "diagnose_cause"


def test_the_state_still_names_the_refused_reading_after_a_rerun() -> None:
    result = fold([READING_REFUSED, PENDING, GREEN])
    assert result.state == "repair_needed"
    assert result.failed_check == REASON
    assert fold([READING_REFUSED, PENDING]).failed_check == REASON


def test_a_green_after_a_red_names_the_refused_reading_again() -> None:
    result = fold([READING_REFUSED, RED, GREEN])
    assert result.state == "repair_needed"
    assert result.failed_check == REASON


def test_reading_missing_does_not_erase_a_refused_reading() -> None:
    result = fold([READING_REFUSED, READING_MISSING, PENDING, GREEN])
    assert result.state == "repair_needed"
    assert result.failed_check == REASON


def test_an_accepted_reading_or_a_new_head_takes_the_refusal_place() -> None:
    assert fold([READING_REFUSED, READ_A]).failed_check is None
    assert fold([READING_REFUSED, READ_A, GREEN]).state == "awaiting_merge"
    assert fold([READING_REFUSED, NEW_B]).failed_check is None
    assert fold([READING_REFUSED, NEW_B, PENDING]).failed_check is None


def test_an_accepted_reading_leaves_a_red_check_named() -> None:
    assert fold([RED, READING_REFUSED, READ_A]).failed_check == "lint"


@pytest.mark.parametrize(
    "row",
    [{**READING_REFUSED, "reader": "other"}, {**READ_A, "reader": "other"}],
    ids=["refusal", "acceptance"],
)
def test_another_reader_is_refused_by_name_before_any_step(
    row: dict[str, Any],
) -> None:
    with pytest.raises(ValueError, match="other than the independent reader: other"):
        fold([row])
    with pytest.raises(ValueError, match="other than the independent reader: other"):
        decide([row])


def test_the_named_reader_is_compared_without_letter_case() -> None:
    assert fold([{**READING_REFUSED, "reader": "READER"}]).state == "repair_needed"
    assert fold([{**READ_A, "reader": "Reader"}, GREEN]).state == "awaiting_merge"


def test_reading_missing_needs_no_reader_and_the_contract_says_so() -> None:
    assert fold([READING_MISSING]).state == "awaiting_reader"
    with pytest.raises(ValueError, match="validation error"):
        fold([{**READING_MISSING, "reader": "reader"}])
    text = " ".join(REDUCER_CONTRACT.read_text(encoding="utf-8").split())
    assert "reading_missing needs no reader" in text


@pytest.mark.parametrize(
    ("writers", "message"),
    [
        ([], "names no writer"),
        (["writer", "other"], "two different writers"),
        (["reader"], "cannot be the independent reader"),
        (["READER"], "cannot be the independent reader"),
    ],
)
def test_the_starting_head_needs_one_writer_who_is_not_the_reader(
    writers: list[str], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        fold([], head_writers=writers)
    with pytest.raises(ValueError, match=message):
        decide([RED], head_writers=writers)


def test_a_request_without_the_writer_field_has_no_next_step() -> None:
    data = load("repair")
    data["delivery"].pop("head_writers", None)
    with pytest.raises(ValueError, match="names no writer"):
        project(data)


def test_the_reader_who_wrote_the_first_head_is_refused_with_another_repair_owner() -> (
    None
):
    data = load("repair")
    assert data["owners"]["repair_owner"] != "reader"
    data["delivery"]["head_writers"] = ["reader"]
    with pytest.raises(ValueError, match="cannot be the independent reader"):
        project(data)


def test_the_readers_own_letter_case_does_not_let_them_write_the_head() -> None:
    with pytest.raises(ValueError, match="cannot be the independent reader"):
        fold([], independent_reader="Reader", head_writers=["reader"])


def test_one_writer_named_twice_in_two_cases_is_one_writer() -> None:
    assert fold([], head_writers=["writer", "Writer"]).state == "awaiting_checks"


def test_the_request_says_whose_names_it_holds() -> None:
    fields = (
        ModelRsdDeliveryReducerRequest.model_fields["head_writers"],
        ModelRsdDeliveryReducerRequest.model_fields["independent_reader"],
        ModelReadingRefused.model_fields["reader"],
        ModelReadingAccepted.model_fields["reader"],
    )
    for field in fields:
        assert field.description is not None
        assert "relay" in field.description


def test_a_blocked_handoff_without_a_failed_control_is_inconclusive() -> None:
    result = fold([*SHORT, {**INCONCLUSIVE, **BLOCKED_NO_CONTROL}])
    assert result.state == "awaiting_handoff"
    assert result.path[-1].trigger == "handoff_inconclusive"


@pytest.mark.parametrize(
    ("row", "message"),
    [
        ({**FAILED, **BLOCKED_NO_CONTROL}, "never handoff_failed"),
        ({**INCONCLUSIVE, "kind": "handoff_verified", **BLOCKED_NO_CONTROL}, "disag"),
        ({**INCONCLUSIVE, "verdict": "BLOCKED", "control_failed": True}, "disag"),
        ({**INCONCLUSIVE, "verdict": "READY", "control_failed": True}, "disag"),
    ],
)
def test_the_other_handoff_outcomes_stay_refused(
    row: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        fold([*SHORT, row])


def test_unknown_history_diagnoses_where_the_limit_would_decide() -> None:
    result = decide([RED], repair_history="unknown")
    assert result.next_action.command == "diagnose_cause"
    assert result.reason == "history_unknown"
    assert result.repairs is None


def test_unknown_history_leaves_every_other_step_unchanged() -> None:
    for rows in ([], [RED, NEW_B], [GREEN], [READ_A, GREEN]):
        known = decide(rows)
        unknown = decide(rows, repair_history="unknown")
        assert unknown.next_action == known.next_action
        assert unknown.reason == known.reason
        assert unknown.repairs is None


def test_unknown_history_never_claims_a_count_from_the_reducer() -> None:
    assert fold([RED, NEW_B], repair_history="unknown").repairs is None
    assert fold([RED, NEW_B]).repairs == 1


def test_a_new_head_resets_the_reading() -> None:
    assert fold([READ_A, NEW_B, GREEN]).state == "awaiting_reader"
    assert fold([READING_REFUSED, NEW_B, GREEN]).state == "awaiting_reader"


def test_reading_missing_resets_an_accepted_reading() -> None:
    result = fold([READ_A, READING_MISSING, PENDING, GREEN])
    assert result.state == "awaiting_reader"


@pytest.mark.parametrize("field", ["accepted_head", "proof_head"])
def test_each_head_of_a_reading_is_compared_on_its_own(field: str) -> None:
    with pytest.raises(ValueError, match="present head"):
        fold([{**READ_A, field: B}])


@pytest.mark.parametrize("limit", [1, 2, 5])
def test_the_repair_limit_is_the_callers_number(limit: int) -> None:
    for count, command in (
        (limit - 1, "repair_current_failure"),
        (limit, "diagnose_cause"),
    ):
        rows: list[dict[str, Any]] = []
        for index in range(count):
            new = f"{index + 1:040x}"
            rows += [
                RED,
                {"kind": "head_replaced", "new_head": new, "actor": "writer"},
            ]
        result = decide([*rows, RED], repair_limit=limit)
        assert result.repairs == count
        assert result.next_action.command == command, json.dumps(rows)
