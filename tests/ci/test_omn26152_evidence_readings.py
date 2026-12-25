# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26152: the recorded readings that bind AC1, AC3 and AC4 of the ticket.

The readings were taken on the shared dev runtime and written as STATUS rows on the
rolling work ledger. The hosted check cannot read the ledger, so the rows' figures are
committed under contracts/evidence/OMN-26152 and these tests read that file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

EVIDENCE = (
    Path(__file__).resolve().parents[2]
    / "contracts"
    / "evidence"
    / "OMN-26152"
    / "ac1-ac3-ac4-readings.json"
)


def _load() -> dict[str, object]:
    data = json.loads(EVIDENCE.read_text())
    assert isinstance(data, dict)
    return data


def test_ac1_names_three_or_more_holders_each_with_a_percentage() -> None:
    block = _load()["ac1_holders"]
    assert isinstance(block, dict)
    assert "py-spy" in block["profile_source"]
    holders = block["holders"]
    assert len(holders) >= 3
    for holder in holders:
        assert holder["name"]
        assert isinstance(holder["percent"], float)
        assert 0 < holder["percent"] <= 100


def test_ac3_each_row_names_a_dev_install_and_an_observation() -> None:
    rows = _load()["ac3_needs_dev_window_rows"]
    assert isinstance(rows, list)
    assert rows
    for row in rows:
        assert row["installed"].startswith("h201:")
        assert row["observed"]
        assert "prod" not in row["installed"].lower()
        assert "prod" not in row["observed"].lower()
    assert "omnimarket#7115" in {row["pr"] for row in rows}


def test_ac4_before_and_after_counts_come_from_one_command() -> None:
    block = _load()["ac4_gap_readings"]
    assert isinstance(block, dict)
    assert block["command"]
    assert block["before"]
    assert block["after"]
    assert all(isinstance(r["count"], int) for r in block["before"] + block["after"])
    assert max(r["count"] for r in block["after"]) < min(
        r["count"] for r in block["before"]
    )
