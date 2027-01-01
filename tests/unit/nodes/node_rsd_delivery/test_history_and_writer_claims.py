# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A request claims no history and no writer that its rows do not give (OMN-26706)."""

import json
from typing import Any

import pytest

from .support import load, project, provenance

pytestmark = pytest.mark.unit

FIXTURE_NAMES = ("recorded-request", "repair", "wait", "verified")
SOURCE = "test claim: the events of this request are the whole history"
WRITER_ROW = "2026-12-30T12:03:00Z"


def clipped() -> dict[str, Any]:
    """The recorded red check, with no word about its history."""
    data = load("recorded-request")
    data["delivery"].pop("repair_history", None)
    data["delivery"].pop("history_source", None)
    return data


def test_a_clipped_record_without_the_history_field_diagnoses() -> None:
    result = project(clipped())
    assert result.repairs is None
    assert result.reason == "history_unknown"
    assert result.next_action
    assert result.next_action.command == "diagnose_cause"


@pytest.mark.parametrize("source", [None, "", "   "])
def test_from_start_without_a_source_is_refused(source: str | None) -> None:
    data = clipped()
    data["delivery"]["repair_history"] = "from_start"
    if source is not None:
        data["delivery"]["history_source"] = source
    with pytest.raises(ValueError, match="history_source"):
        project(data)


def test_a_source_alone_does_not_claim_a_complete_history() -> None:
    data = clipped()
    data["delivery"]["history_source"] = SOURCE
    assert project(data).repairs is None


@pytest.mark.parametrize("name", FIXTURE_NAMES)
def test_each_example_says_whether_it_was_recorded_or_derived(name: str) -> None:
    note = provenance(name)
    assert note["kind"] in ("derived", "recorded_events_derived_claims")
    assert note["head_writers"]
    assert note["repair_history"]


def test_the_recorded_example_cites_the_row_that_names_its_writer() -> None:
    head = load("recorded-request")["delivery"]["head_sha"]
    cited = provenance("recorded-request")["head_writers"]
    assert WRITER_ROW in cited
    assert head in cited


def test_the_writer_is_never_taken_from_the_repair_owner() -> None:
    data = load("recorded-request")
    del data["delivery"]["head_writers"]
    assert data["owners"]["repair_owner"]
    with pytest.raises(ValueError, match="names no writer"):
        project(json.loads(json.dumps(data)))
