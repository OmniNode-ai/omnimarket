# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The program that sends queued lines asks both questions before it sends one (OMN-28209 AC1 and AC7).

Every test runs ``runtime_fill_tick.main``, the fill-tick pass's own entry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect import (
    runtime_lane_queue_fill as fill,
)
from tests.nodes.node_lab_fill_temporal_effect.test_queue_place_already_met import (
    HEAD,
    TICKET,
    _said,
    _Sender,
    _Unit,
)
from tests.nodes.node_lab_fill_temporal_effect.test_refuse_after_two_empty import (
    NOW,
    SETTING,
    TWO_EMPTY,
    _brief,
    _document,
    _Ledger,
)

pytestmark = pytest.mark.unit

PROCEED = _said(f"RSD-READ-FIRST PROCEED ticket={TICKET} head={HEAD}")


def test_refused_after_two_empty_through_the_sender(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(fill, "_ask", _Ledger(TWO_EMPTY))
    sent = _Sender(
        monkeypatch,
        tmp_path,
        _Unit((0, PROCEED)),
        host="",
        brief=_brief("AC1"),
        now=NOW,
        earlier={lane: _document(lane, _brief("AC1")) for lane in ("q-old1", "q-old2")},
        documents={"lane_queue_empty_endings": SETTING},
        environ={"ONEX_LEDGER_BUS_READ_COMMAND": "ledger query"},
    )
    assert sent.code == 0
    assert sent.lab.sent == []
    assert sent.state() == "refused"
    (row,) = [r for r in sent.rows if " | STATUS | lane=q-a " in r]
    assert "q-old1" in row
    assert "q-old2" in row


def test_a_proceed_answer_through_the_sender_places_the_job_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent = _Sender(monkeypatch, tmp_path, _Unit((0, PROCEED)))
    assert len(sent.unit.sent) == 1
    assert sent.lab.sent == ["q-a"]
    assert sent.rows == []
    assert (
        f"lane-queue READ-FIRST q-a: RSD-READ-FIRST PROCEED ticket={TICKET}"
        in capsys.readouterr().err
    )


def test_a_pass_with_no_clone_folder_places_the_job_and_says_why(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sent = _Sender(monkeypatch, tmp_path, _Unit((0, PROCEED)), with_clone_folder=False)
    assert sent.unit.sent == []
    assert sent.lab.sent == ["q-a"]
    assert "lane-queue READ-FIRST-OFF: OMNI_HOME is not set" in capsys.readouterr().err


def test_a_pass_with_no_reading_host_runs_no_lab_command(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    sent = _Sender(monkeypatch, tmp_path, _Unit((0, PROCEED)), host="")
    assert sent.unit.sent == []
    assert sent.lab.sent == ["q-a"]
