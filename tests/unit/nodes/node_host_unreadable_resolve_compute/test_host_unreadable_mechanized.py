# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Friction replay of every recorded host-unreadable case, including the NO-ROUTE row with other declared paths (OMN-27123)."""

import json
from pathlib import Path

import pytest

from omnimarket.models.model_host_unreadable import (
    EnumUnreadableAction,
    ModelHostUnreadableRequest,
    ModelHostUnreadableRow,
)
from omnimarket.nodes.node_host_unreadable_resolve_compute.handlers.handler_host_unreadable import (
    HandlerHostUnreadable,
    detect,
)

pytestmark = [pytest.mark.unit]

FIXTURES = Path(__file__).parent / "fixtures"


def _rows(name: str) -> tuple[ModelHostUnreadableRow, ...]:
    data = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return tuple(ModelHostUnreadableRow(**r) for r in data["recorded"])


def _handle(
    rows: tuple[ModelHostUnreadableRow, ...], retries: dict[str, int] | None = None
) -> tuple[EnumUnreadableAction, ...]:
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(rows=rows, max_retries=2, retries_done=retries or {})
    )
    assert all(
        r.resolved_in_code or r.action is EnumUnreadableAction.QUEUE_FOR_OPERATOR
        for r in out.resolutions
    )
    return tuple(r.action for r in out.resolutions)


def test_host_unreadable_mechanized_detector_reads_declared_paths_and_owner() -> None:
    (row,) = _rows("rows_2026-10-21.json")
    det = detect(row)
    assert det.declared_paths == ("h902", "h902.local")
    assert det.owner == "the owner of the lab host table"
    assert det.answered_path is None


def test_host_unreadable_mechanized_no_route_retries_other_declared_paths() -> None:
    rows = _rows("rows_2026-10-21.json")
    assert _handle(rows) == (EnumUnreadableAction.RETRY_OTHER_PATHS,)


def test_host_unreadable_mechanized_spent_retries_mark_host_out_and_name_owner() -> (
    None
):
    rows = _rows("rows_2026-10-21.json")
    out = HandlerHostUnreadable().handle(
        ModelHostUnreadableRequest(
            rows=rows, max_retries=2, retries_done={rows[0].row_id: 2}
        )
    )
    (res,) = out.resolutions
    assert res.action is EnumUnreadableAction.MARK_OUT_OF_PLACEMENT
    assert res.resolved_in_code
    assert "the owner of the lab host table" in res.proposal


def test_host_unreadable_mechanized_replay_all_recorded_cases(
    recorded: tuple[ModelHostUnreadableRow, ...], control: ModelHostUnreadableRow
) -> None:
    got = _handle((*_rows("rows_2026-10-21.json"), *recorded, control))
    assert got == (
        EnumUnreadableAction.RETRY_OTHER_PATHS,
        EnumUnreadableAction.RECORD_PATH,
        EnumUnreadableAction.RETRY_READ,
        EnumUnreadableAction.RETRY_READ,
        EnumUnreadableAction.QUEUE_FOR_OPERATOR,
    )
