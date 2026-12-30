# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The plan step's answer says what the second-reader read did with the changes that asked (OMN-27838)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers import lane_queue
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementLook,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_second_reader import (
    ModelSecondReaderLimits,
)
from tests.nodes.node_lab_fill_temporal_effect.test_second_reader_lines_omn27838 import (
    ASK,
    LANE_STEM,
    PR,
    REMOTE,
    _binding,
    _Draft,
)

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _limits(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings store holds the read's limits."""
    monkeypatch.setattr(
        fill,
        "read_second_reader_limits",
        lambda *_args, **_kwargs: ModelSecondReaderLimits(
            lookback_seconds=172800, max_lines_per_pass=4
        ),
    )


def _outcome(
    draft: _Draft, capsys: pytest.CaptureFixture[str], **env: str
) -> dict[str, Any]:
    """Run the real plan verb and read back only what it answered: standard output's last line."""
    capsys.readouterr()
    draft.plan(**env)
    answer = capsys.readouterr().out.strip().splitlines()[-1]
    read: dict[str, Any] = json.loads(answer)["second_readers"]
    return read


def test_a_failed_read_of_the_rows_is_in_the_answer(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    key = fill.load_queue_config(str(tmp_path))["lane_rows"]["command_env"]
    failing = (
        f"{sys.executable} {tmp_path / 'reader.py'} {tmp_path / 'rows.json'} "
        "'second reader'"
    )
    (why,) = _outcome(draft, capsys, **{key: failing})["unread"]
    assert why.startswith("pass failed: ")


def test_a_loaded_line_is_named(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    outcome = _outcome(draft, capsys)
    assert outcome["loaded"] == [f"{LANE_STEM}{draft.head[:8]}-v"]
    again = _outcome(draft, capsys)
    assert again["loaded"] == []
    assert again["passed_over"] == [f"{PR}: already answered at head {draft.head}"]


def test_a_held_change_names_its_holder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    draft.rows.append(draft.row("CLAIM", "q-holds", f"pr={PR} | {REMOTE}"))
    outcome = _outcome(draft, capsys)
    assert outcome["held"] == [f"{PR}: held by q-holds"]
    assert outcome["loaded"] == []


@pytest.mark.parametrize(
    ("case", "why"),
    [
        ("moved", "not an open draft at the named head"),
        ("accepted", "already carries the acceptance at head"),
    ],
)
def test_a_change_passed_over_says_why(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], case: str, why: str
) -> None:
    contract = None
    if case == "accepted":
        contract = {
            "delivers": ["AC1"],
            "dod_evidence": [{"id": "d", "ac_bindings": [_binding("lane=q-read")]}],
        }
    draft = _Draft(tmp_path, contract)
    if case == "moved":
        draft.facts = {**draft.facts, "head_sha": "b" * 40}
    (said,) = _outcome(draft, capsys)["passed_over"]
    assert said.startswith(f"{PR}: ")
    assert why in said


def test_a_change_over_the_limit_says_so(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        fill,
        "read_second_reader_limits",
        lambda *_args, **_kwargs: ModelSecondReaderLimits(
            lookback_seconds=172800, max_lines_per_pass=0
        ),
    )
    outcome = _outcome(_Draft(tmp_path), capsys)
    assert outcome["passed_over"] == [f"{PR}: over the limit of 0 lines a pass"]


def test_a_line_the_load_refuses_is_in_the_answer(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    draft = _Draft(tmp_path)
    name = f"{LANE_STEM}{draft.head[:8]}-v"
    refusal = lane_queue.ModelLineRefusal(lane=name, ticket="OMN-1", reason="nope")
    monkeypatch.setattr(fill, "load_text", lambda *_a, **_k: ({}, [refusal]))
    outcome = _outcome(draft, capsys)
    assert outcome["refused"] == [f"{name}: nope"]
    assert outcome["loaded"] == []


def test_no_open_draft_says_the_ledger_was_not_read(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    draft = _Draft(tmp_path)
    draft.facts = {**draft.facts, "draft": False}
    assert _outcome(draft, capsys)["passed_over"] == [
        "no open draft: the ledger was not read"
    ]


def test_intake_placement_parity_a_line_the_load_left_is_asked_again(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One line loaded, one refused, one left: two are settled and the third is loaded by the next pass, once."""
    draft = _Draft(tmp_path)
    changes = (PR, "omnimarket#8", "omnimarket#9")
    for pr in changes[1:]:
        draft.others[pr] = dict(draft.facts)
        draft.rows.append(
            draft.ask(text=f"OmniNode-ai/{pr} (draft) head {draft.head} {ASK}.")
        )
    loaded, refused, left = (
        f"reading2-{pr.replace('#', '-')}-{draft.head[:8]}-v" for pr in changes
    )

    def one_refused(*args: Any) -> Any:
        lines = {lane: raw for lane, raw in args[4].items() if lane != refused}
        said = [
            lane_queue.ModelLineRefusal(lane=refused, ticket="OMN-1", reason="nope")
        ]
        return lines, said if refused in args[4] else [], ModelPlacementLook()

    monkeypatch.setattr(fill, "_placement_check", one_refused)
    asked: list[list[str]] = []
    real_load = fill.load_text

    def spy(*args: Any, **kwargs: Any) -> Any:
        asked.append([line.split("\t")[0] for line in args[4].splitlines()])
        return real_load(*args, **kwargs)

    monkeypatch.setattr(fill, "load_text", spy)
    assert draft.queue().lease(left, "another-load")

    first = _outcome(draft, capsys)
    assert first["loaded"] == [loaded]
    assert first["refused"] == [f"{refused}: nope"]
    (why,) = first["passed_over"]
    assert why.startswith(f"{changes[2]}: NOT-LOADED: {left} is held by another-load")
    settled = [
        draft.queue().document(f"{fill.SECOND_READER_PREFIX}{pr}@{draft.head}")
        for pr in changes
    ]
    assert settled == [loaded, refused, None]

    assert draft.queue().release(left, "another-load", "its load ended")
    assert _outcome(draft, capsys)["loaded"] == [left]
    assert _outcome(draft, capsys)["loaded"] == []
    assert asked == [[loaded, refused, left], [left]]
    assert draft.queue().document(left) is not None
