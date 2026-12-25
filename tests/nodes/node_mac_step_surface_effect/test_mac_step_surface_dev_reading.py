# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded dev-lane reading of one Mac step and its surfacing MSG replays through the node (OMN-27737)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from omnimarket.models.mac_step.model_mac_step import ModelMacStepRequest
from omnimarket.nodes.node_mac_step_compute.handlers.handler_mac_step import (
    HandlerMacStep,
)
from omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface import (
    HandlerMacStepSurface,
)
from omnimarket.nodes.node_mac_step_surface_effect.models.model_mac_step_surface import (
    ModelMacStepSurfaceRequest,
    ModelMacStepSurfaceResult,
)
from omnimarket.nodes.node_mac_step_surface_effect.runtime_mac_step_surface_tick import (
    _container,
)

from .test_mac_step_surface_tick import _Appender

pytestmark = pytest.mark.unit

READING = (
    Path(__file__).parents[2]
    / "fixtures"
    / "mac_step_dev_reading"
    / "omn27737_dev_ledger_rows.txt"
)


def _cells(row: str) -> list[str]:
    return [c.strip() for c in row.split("|")]


def _rows(row_type: str, kind: str) -> list[str]:
    return [
        line
        for line in READING.read_text(encoding="utf-8").splitlines()
        if not line.startswith("#")
        and _cells(line)[1] == row_type
        and f"kind={kind}" in _cells(line)
    ]


def _recorded() -> tuple[str, str]:
    (status,) = _rows("STATUS", "mac-step")
    (msg,) = _rows("MSG", "mac-step-surface")
    return status, msg


def _step(row: str) -> str:
    return next(c for c in _cells(row) if c.startswith("step="))


def _surface(*rows: str) -> tuple[ModelMacStepSurfaceResult, _Appender]:
    appender = _Appender()
    handler = HandlerMacStepSurface(asyncio.run(_container(appender)))
    result = handler.handle(
        ModelMacStepSurfaceRequest(
            operation="surface_open",
            ledger_lines=rows,
            now=_cells(_recorded()[1])[0],
        )
    )
    return result, appender


def test_dev_reading_holds_one_step_row_and_its_later_surfacing_msg() -> None:
    status, msg = _recorded()
    assert "from=mac-step-surface" in _cells(msg)
    assert _step(status) == _step(msg)
    assert _cells(msg)[0] > _cells(status)[0]


def test_dev_reading_step_row_is_open() -> None:
    status, msg = _recorded()
    result = HandlerMacStep().handle(
        ModelMacStepRequest(ledger_lines=(status,), now=_cells(msg)[0])
    )
    assert result.open_count == 1
    assert f"step={result.open_steps[0].step_id}" == _step(status)


def test_dev_reading_node_writes_the_recorded_msg() -> None:
    status, msg = _recorded()
    result, appender = _surface(status)
    assert result.outcome == "surfaced"
    assert result.rows == (msg,)
    assert len(appender.sent) == 1


def test_dev_reading_surfaced_step_is_not_sent_again() -> None:
    result, appender = _surface(*_recorded())
    assert result.outcome == "none-open"
    assert appender.sent == []


def test_dev_reading_msg_alone_opens_no_step() -> None:
    result, appender = _surface(_recorded()[1])
    assert result.outcome == "none-open"
    assert appender.sent == []
