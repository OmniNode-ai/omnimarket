# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded dev-lane reading of the Mac-step rows (OMN-27737 AC4).

A hosted runner cannot reach the lab, so this judges the recorded reading and does not read the lane again.
It holds the reading to what the shipped node does: the request ids are the node's own derivation, the
typed row is an open step to the node's judge, and the recorded MSG is what stops a second surfacing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.models.mac_step.model_mac_step import ModelMacStepRequest
from omnimarket.nodes.node_lab_fill_effect.handlers.helpers_lab_fill_effect import (
    request_id,
)
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)
from tests.nodes.node_mac_step_surface_effect.test_mac_step_surface import (
    _handler,
    _surface,
)

pytestmark = pytest.mark.unit

_READING = (
    Path(__file__).parents[2]
    / "fixtures"
    / "mac_step_surface"
    / "dev_lane_reading.json"
)


def _rows(kind: str) -> tuple[str, ...]:
    reads = json.loads(_READING.read_text(encoding="utf-8"))["reads"]
    read = next(r for r in reads if r["kind"] == kind)
    assert read["status"] == "ok"
    return tuple(read["rows"])


def _cell(row: str, key: str) -> str:
    cells = [c.strip() for c in row.split("|")]
    return next(c.removeprefix(f"{key}=") for c in cells if c.startswith(f"{key}="))


def test_dev_lane_reading_holds_a_mac_step_row_and_its_surfacing_msg() -> None:
    (step_row,) = _rows("STATUS")
    (msg,) = _rows("MSG")
    step_id = _cell(step_row, "step")
    assert _cell(step_row, "kind") == "mac-step"
    assert _cell(msg, "kind") == "mac-step-surface"
    assert _cell(msg, "step") == step_id
    assert _cell(msg, "from") == "mac-step-surface"
    assert msg.split("|")[0] > step_row.split("|")[0]
    assert _cell(step_row, "req") == str(request_id("mac-step", step_id))
    assert _cell(msg, "req") == str(request_id("mac-step-surface", step_id))


def test_dev_lane_reading_step_was_open() -> None:
    (step_row,) = _rows("STATUS")
    assert _rows("CLAIM") == ()
    judged = HandlerMacStep().handle(
        ModelMacStepRequest(
            ledger_lines=(step_row, *_rows("CLAIM")), now="2026-12-25T08:24:22Z"
        )
    )
    assert [s.step_id for s in judged.open_steps] == [_cell(step_row, "step")]


async def test_dev_lane_reading_msg_is_the_one_surfacing() -> None:
    (step_row,) = _rows("STATUS")
    handler, appender = await _handler()
    assert handler.handle(_surface((step_row,))).outcome == "surfaced"
    assert len(appender.sent) == 1
    again, unused = await _handler()
    assert again.handle(_surface((step_row, *_rows("MSG")))).outcome == "none-open"
    assert unused.sent == []
