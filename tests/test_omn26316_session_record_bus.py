# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26316: a reader on a host with no session directory sees the lanes and the settings.

The lanes come from lane_work_workflow rows (fed by lane-work-transition events) and the
session settings from a record in the overlay store, so no file on one machine feeds a reader.
Exemplar: tests/test_omn22468_session_files_port.py (injected fake ports, absent disk content).
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import pytest
from omnibase_core.enums.enum_lane_work_state import EnumLaneWorkState
from omnibase_core.types import JsonType

from omnimarket.handlers.session_record_reader import (
    SESSION_ENV_OVERLAY_PREFIX,
    SessionRecordReader,
)
from omnimarket.nodes.node_projection_lane_work.models.model_lane_work_row import (
    ModelLaneWorkRow,
)
from omnimarket.nodes.node_session_front_door_compute.handlers import session_files

NOW = datetime(2026, 12, 9, 23, 0, tzinfo=UTC)


def _row(wid: str, state: EnumLaneWorkState) -> ModelLaneWorkRow:
    return ModelLaneWorkRow(
        workflow_id=wid,
        state=state,
        last_event_kind="transition",
        seq=1,
        started_at=NOW,
        last_receipt_at=NOW,
        transitions_taken=0,
        help_request_count=0,
        duration_seconds=0,
    )


class FakeRows:
    def __init__(self, rows: list[ModelLaneWorkRow]) -> None:
        self.rows = rows
        self.asked: list[str] = []

    def read_lane_rows(self, session_lane: str) -> list[ModelLaneWorkRow]:
        self.asked.append(session_lane)
        return self.rows


class FakeStore:
    def __init__(self, records: dict[str, Mapping[str, JsonType]]) -> None:
        self.records = records
        self.written: list[Mapping[str, JsonType]] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, JsonType] | None:
        return self.records.get(overlay_id)

    async def write_version(self, record: Mapping[str, JsonType]) -> bool:
        self.written.append(record)
        return True


def _reader() -> tuple[SessionRecordReader, FakeRows, FakeStore]:
    rows = FakeRows(
        [
            _row("lane-a", EnumLaneWorkState.CLAIMED),
            _row("lane-b", EnumLaneWorkState.HANDED_OFF),
            _row("lane-c", EnumLaneWorkState.BLOCKED),
        ]
    )
    store = FakeStore(
        {
            SESSION_ENV_OVERLAY_PREFIX + "sess-1": {
                "overlay_id": SESSION_ENV_OVERLAY_PREFIX + "sess-1",
                "values": {"SESSION_LANE": "sess-1", "GOAL_TICKET": "OMN-1"},
            }
        }
    )
    return SessionRecordReader(rows, store), rows, store


def test_lanes_with_no_session_directory(tmp_path: Path) -> None:
    reader, rows, _ = _reader()
    root = tmp_path / "absent"
    assert not root.exists()
    assert session_files.lanes(root, "sess-1", None, record=reader) == [
        "lane-a",
        "lane-b",
        "lane-c",
    ]
    assert session_files.lanes(root, "sess-1", "handed-off", record=reader) == [
        "lane-b"
    ]
    assert session_files.lanes(root, "sess-1", "terminal", record=reader) == ["lane-c"]
    assert rows.asked


def test_session_settings_with_no_session_directory(tmp_path: Path) -> None:
    reader, _, _ = _reader()
    lines = session_files.show(tmp_path / "absent", "sess-1", record=reader)
    assert lines == ["SESSION_LANE=sess-1", "GOAL_TICKET=OMN-1"]


def test_missing_record_and_directory_still_refuses(tmp_path: Path) -> None:
    reader, _, _ = _reader()
    with pytest.raises(session_files.RefusedError):
        session_files.show(tmp_path / "absent", "other", record=reader)


def test_directory_wins_when_present(tmp_path: Path) -> None:
    reader, _, _ = _reader()
    (tmp_path / "sess-1").mkdir()
    (tmp_path / "sess-1" / "session.env").write_text("A=1\n")
    assert session_files.show(tmp_path, "sess-1", record=reader) == ["A=1"]


def test_init_records_settings_in_the_store(tmp_path: Path) -> None:
    reader, _, store = _reader()
    wrote = asyncio.run(reader.write_session_env("sess-2", "A=1\nB=two\n"))
    assert wrote is True
    rec = store.written[0]
    assert rec["overlay_id"] == SESSION_ENV_OVERLAY_PREFIX + "sess-2"
    assert rec["values"] == {"A": "1", "B": "two"}
