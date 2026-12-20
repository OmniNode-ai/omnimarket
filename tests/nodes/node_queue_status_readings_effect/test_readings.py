# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Readings of the queue-status readings effect, from recorded real outputs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from omnimarket.nodes.node_queue_status_readings_effect.handlers.readings import (
    compute_delegation_share,
    drain_reading_from_reader,
    parse_liveness_receipt,
    write_reading,
)

pytestmark = pytest.mark.unit

FIXTURES = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 1. parse_liveness_receipt
# ---------------------------------------------------------------------------


class TestParseLivenessReceipt:
    def test_recorded_receipt_unconfigured_binding(self):
        stdout = _load_fixture("liveness_receipt_recorded.json")
        reading = parse_liveness_receipt(stdout)
        assert reading.status == "UNKNOWN"
        assert "projection_binding_unconfigured" in reading.reason

    def test_result_replaced_by_terminal_payload(self):
        stdout = _load_fixture("liveness_receipt_recorded.json")
        env = json.loads(stdout)
        env["result"] = env["result"]["terminal_payload"]
        modified_stdout = json.dumps(env)
        reading = parse_liveness_receipt(modified_stdout)
        assert reading.status == "UNKNOWN"
        assert "projection_binding_unconfigured" in reading.reason

    def test_empty_projection_is_never_healthy_zero(self):
        stdout = _load_fixture("liveness_receipt_recorded.json")
        env = json.loads(stdout)
        payload = env["result"]["terminal_payload"]
        payload["ok"] = True
        payload["rows"] = []
        payload["row_count"] = 0
        env["result"] = payload
        modified_stdout = json.dumps(env)
        reading = parse_liveness_receipt(modified_stdout)
        assert reading.status == "UNKNOWN"
        assert "no rows" in reading.reason

    def test_ok_with_rows(self):
        stdout = _load_fixture("liveness_receipt_recorded.json")
        env = json.loads(stdout)
        payload = env["result"]["terminal_payload"]
        payload["ok"] = True
        payload["rows"] = [
            {"process_id": "a", "verdict": "healthy"},
            {"process_id": "b", "verdict": "stale"},
        ]
        payload["row_count"] = 2
        env["result"] = payload
        modified_stdout = json.dumps(env)
        reading = parse_liveness_receipt(modified_stdout)
        assert reading.status == "OK"
        assert reading.process_count == 2
        assert reading.verdict_counts == {"healthy": 1, "stale": 1}

    def test_no_json_line(self):
        reading = parse_liveness_receipt("this is not json at all\nno json here")
        assert reading.status == "UNKNOWN"
        assert "without a result" in reading.reason


# ---------------------------------------------------------------------------
# 2. compute_delegation_share
# ---------------------------------------------------------------------------


class TestComputeDelegationShare:
    def test_recorded_rows_counts(self):
        rows_text = _load_fixture("terminal_rows_1h_recorded.txt")
        since = datetime(2025, 1, 1, tzinfo=UTC)
        reading = compute_delegation_share(rows_text, since)

        # Independent counting loop
        lanes: dict[str, dict[str, str]] = {}
        for line in rows_text.strip().splitlines():
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 3:
                continue
            lane_cell = parts[2]
            if not lane_cell.startswith("lane="):
                continue
            lane_name = lane_cell[len("lane=") :]
            meta: dict[str, str] = {}
            for p in parts[3:]:
                for word in p.split():
                    if "=" in word:
                        k, v = word.split("=", 1)
                        meta[k] = v
            if lane_name not in lanes:
                lanes[lane_name] = {}
            lanes[lane_name].update(meta)

        delegating = set()
        zero_with_reason = set()
        silent = set()
        for lane_name, meta in lanes.items():
            delegated_str = meta.get("delegated", "0")
            runs = meta.get("runs", "")
            delegation_reason = meta.get("delegation_reason", "")
            try:
                delegated_val = int(delegated_str)
            except ValueError:
                delegated_val = 0
            if delegated_val > 0 and runs:
                delegating.add(lane_name)
            elif delegated_val == 0 and delegation_reason:
                zero_with_reason.add(lane_name)
            else:
                silent.add(lane_name)

        assert reading.lanes == len(lanes)
        assert reading.lanes_delegating == len(delegating)
        assert reading.lanes_zero_with_reason == len(zero_with_reason)
        assert reading.lanes_silent == len(silent)
        assert (
            reading.lanes
            == reading.lanes_delegating
            + reading.lanes_zero_with_reason
            + reading.lanes_silent
        )

    def test_runs_cited_is_positive(self):
        rows_text = _load_fixture("terminal_rows_1h_recorded.txt")
        since = datetime(2025, 1, 1, tzinfo=UTC)
        reading = compute_delegation_share(rows_text, since)
        assert reading.runs_cited == 11


# ---------------------------------------------------------------------------
# 3. drain_reading_from_reader
# ---------------------------------------------------------------------------


class TestDrainReadingFromReader:
    def test_ok_status(self):
        stdout = "rows=81 path=/some/rows.txt"
        stderr = _load_fixture("reader_stderr_recorded.txt")
        rows_path = Path("/fake/rows.txt")
        reading = drain_reading_from_reader(stdout, stderr, rows_path, 1)
        assert reading.status == "OK"
        assert reading.source == "node"
        assert reading.matched == 81
        assert reading.elapsed_s == pytest.approx(28.771)
        assert reading.hours == 1

    def test_unreadable_status(self):
        stdout = ""
        stderr = "READER ... status=unreadable reason=answer-over-stdout-bound"
        rows_path = Path("/fake/rows.txt")
        reading = drain_reading_from_reader(stdout, stderr, rows_path, 2)
        assert reading.status == "UNKNOWN"


# ---------------------------------------------------------------------------
# 4. write_reading
# ---------------------------------------------------------------------------


class TestWriteReading:
    def test_writes_json_with_produced_at(self, tmp_path):
        payload = {"key": "value", "count": 42}
        produced_at = datetime(2025, 6, 15, 12, 30, 0, tzinfo=UTC)
        result_path = write_reading(tmp_path, "test_reading", payload, produced_at)

        assert result_path.exists()
        assert result_path == tmp_path / "test_reading.json"

        data = json.loads(result_path.read_text(encoding="utf-8"))
        assert data["key"] == "value"
        assert data["count"] == 42
        assert data["produced_at"] == "2025-06-15T12:30:00Z"

        # No temp file left behind
        files = list(tmp_path.iterdir())
        assert len(files) == 1
        assert files[0].name == "test_reading.json"
