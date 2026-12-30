# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28330 AC2: a fill pass turns the newest list into queue lines, through the load ``queue-load`` runs."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementLineNote,
    ModelPlacementLook,
)
from tests.unit.nodes.node_lab_fill_temporal_effect.owed_reading_seam import (
    NOW,
    Pass,
    listing,
    owed,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _umbrella_tickets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-1")


def test_one_line_per_requirement_with_its_words_and_the_recording_command(
    tmp_path: pytest.TempPathFactory,
) -> None:
    run = Pass(tmp_path, listing(owed("OMN-9001", "AC1"), owed("OMN-9002", "AC3")))

    answer = run.read()

    assert answer["unread"] == []
    assert answer["refused_names"] == []
    assert len(answer["stored_names"]) == 2
    brief = run.brief(answer["stored_names"][0])
    assert "kind: analysis" in brief
    assert "> AC1: integrated: the thing of OMN-9001 runs" in brief
    assert "onex ticket record-reading" in brief
    assert "a" * 64 in brief
    assert len(run.queue().pending()) == 2


def test_never_more_in_one_pass_than_the_stored_limit(
    tmp_path: pytest.TempPathFactory,
) -> None:
    entries = [owed(f"OMN-{9000 + n}", "AC1") for n in range(5)]
    run = Pass(tmp_path, listing(*entries), max_lines=2)

    first = run.read()
    second = run.read()
    third = run.read()

    assert [len(a["stored_names"]) for a in (first, second, third)] == [2, 2, 1]
    assert len(run.queue().rows()) == 5


def test_never_a_second_line_for_the_same_text_and_merged_changes(
    tmp_path: pytest.TempPathFactory,
) -> None:
    run = Pass(tmp_path, listing(owed("OMN-9001", "AC1")))
    run.read()

    run.publications = listing(owed("OMN-9001", "AC1"), run_id="later")
    again = run.read()

    assert again["stored_names"] == []
    assert len(run.queue().rows()) == 1


@pytest.mark.parametrize(
    "changed",
    [
        {"criterion_hash": "b" * 64},
        {"merged_changes": ("omnimarket@fedcba987654",)},
    ],
)
def test_a_new_text_or_a_new_merge_is_a_new_line(
    tmp_path: pytest.TempPathFactory, changed: dict[str, object]
) -> None:
    run = Pass(tmp_path, listing(owed("OMN-9001", "AC1")))
    run.read()

    run.publications = listing(owed("OMN-9001", "AC1", **changed))
    again = run.read()

    assert len(again["stored_names"]) == 1


def test_the_newest_list_is_the_one_read(tmp_path: pytest.TempPathFactory) -> None:
    newer = listing(owed("OMN-9002", "AC1"), finished_at=NOW - timedelta(seconds=5))
    older = listing(owed("OMN-9001", "AC1"), finished_at=NOW - timedelta(seconds=50))
    run = Pass(tmp_path, older + newer)

    answer = run.read()

    assert [n.split("-")[1:3] for n in answer["stored_names"]] == [["omn", "9002"]]


def test_intake_placement_parity_a_reading_line_stored_unknown_is_settled(
    tmp_path: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    run = Pass(tmp_path, listing(owed("OMN-9001", "AC1")))

    def unread(*args: Any) -> Any:
        notes = tuple(
            ModelPlacementLineNote(lane=lane, reason="placement-unknown")
            for lane in args[4]
        )
        look = ModelPlacementLook(looked=len(notes), unknown=notes)
        return dict(args[4]), [], look

    monkeypatch.setattr(fill, "_placement_check", unread)
    assert len(run.read()["stored_names"]) == 1
    assert run.read()["stored_names"] == [], "a stored line is not owed again"
