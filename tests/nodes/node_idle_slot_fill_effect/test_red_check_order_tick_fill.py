# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26624 -- the throughput tick's fill orders a lane on a red delegation check before other work."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from omnimarket.models.model_priority_rules import ModelRedCheckReading
from omnimarket.nodes.node_idle_slot_fill_effect.handlers import (
    handler_idle_slot_fill as fill,
)
from omnimarket.nodes.node_idle_slot_fill_effect.models import (
    ModelIdleSlotFillRequest,
    ModelLabFillRequest,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-24T12:00:00Z"


def _item(key: str, fact: str) -> dict[str, str]:
    return {"kind": "board-pr", "key": key, "repo": "", "name": key, "fact": fact}


def _request(
    reading: ModelRedCheckReading | None, *items: dict[str, str]
) -> ModelIdleSlotFillRequest:
    return ModelIdleSlotFillRequest(
        now=NOW,
        hosts=[{"name": "h1", "admission": {"claude_slots": 1}}],
        lines=["MISSING lab-headroom:h1 free"],
        board=list(items),
        standing_tickets={"board-pr": "OMN-1001", "m4-board-red": "OMN-1002"},
        red_check_reading=reading,
    )


@pytest.fixture
def one_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fill, "_HEADROOM", re.compile(r".*:(?P<host>h1) "))
    monkeypatch.setattr(
        fill, "admitted_slots", lambda _host, engine, _now: int(engine == "claude")
    )


FEATURE = _item("feature", "a feature")
RED = _item("red", "the check C13 times out")


def _reading(*red: str) -> ModelRedCheckReading:
    return ModelRedCheckReading(red=red, read_from="probe-results")


def test_red_check_item_takes_the_one_free_slot(one_slot: None) -> None:
    result = fill.HandlerIdleSlotFill().handle(_request(_reading("C13"), FEATURE, RED))
    assert [s["key"] for s in result.sends] == ["red"]
    assert result.sends[0]["priority_class"] == "factory-unblock"
    assert result.red_check_unplaced == ()
    assert result.red_check_report is None


def test_green_check_keeps_the_order(one_slot: None) -> None:
    result = fill.HandlerIdleSlotFill().handle(_request(_reading(), FEATURE, RED))
    assert [s["key"] for s in result.sends] == ["feature"]


def test_red_check_no_item_names_is_placed_before_other_work(one_slot: None) -> None:
    result = fill.HandlerIdleSlotFill().handle(_request(_reading("C14"), FEATURE))
    assert [s["key"] for s in result.sends] == ["red-check:C14"]
    assert result.sends[0]["priority_class"] == "factory-unblock"
    assert result.red_check_unplaced == ()


def test_red_check_with_no_ticket_is_reported_unplaced(one_slot: None) -> None:
    request = _request(_reading("C14"), FEATURE)
    object.__setattr__(request, "standing_tickets", {"board-pr": "OMN-1001"})
    result = fill.HandlerIdleSlotFill().handle(request)
    assert [s["key"] for s in result.sends] == ["feature"]
    assert result.red_check_unplaced == ("C14",)


def test_unreadable_result_is_reported_and_order_kept(one_slot: None) -> None:
    result = fill.HandlerIdleSlotFill().handle(
        _request(
            ModelRedCheckReading(unreadable="probe-results: refused"), FEATURE, RED
        )
    )
    assert [s["key"] for s in result.sends] == ["feature"]
    assert result.red_check_report is not None
    assert result.red_check_report.startswith("RED-CHECK-UNREADABLE:")
    assert "probe-results: refused" in result.red_check_report


def test_lab_fill_reports_the_result_no_reader_could_read(tmp_path: Path) -> None:
    result = fill.HandlerLabFill().handle(
        ModelLabFillRequest(
            now=NOW,
            request={},
            lines=[],
            launch=None,
            state_dir=tmp_path,
            backlog=None,
            runner=tmp_path / "runner.py",
            read_only=True,
        )
    )
    reports = [f for f in result.found if f[1] == "lab-fill-red-check"]
    assert len(reports) == 1
    assert reports[0][2].startswith("RED-CHECK-UNREADABLE:")
