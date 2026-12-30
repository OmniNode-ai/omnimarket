# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-24262: the host unit's tick closes a finished lane's open CLAIM from its receipt, once.

The tick takes no setting of its own: its look-back window is the schedule overlay's ``window_seconds``, and the
sweep's receipts directory is the one its overlay names. Recorded shape (five whys 2026-12-17): a lane's CLAIM stood
open for hours with no TERMINAL while its receipt on the host's disk said done.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_lane_result_sweep_effect.runtime_lane_result_sweep_tick import (
    main,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    InMemoryLedger,
)
from tests.nodes.node_lane_result_sweep_effect.lane_result_sweep_support import (
    claim,
    overlay,
)

pytestmark = pytest.mark.unit

LANE = "tick-lane-1"
TICKET = "OMN-24262"
NOW = datetime(2026, 12, 17, 5, 0, tzinfo=UTC)
SCHEDULE_NODE = "node_lane_result_sweep_scheduled_effect"
SWEEP_NODE = "node_lane_result_sweep_effect"


def _environ(tmp_path: Path, window_seconds: int = 10800) -> dict[str, str]:
    receipts = tmp_path / "receipts"
    receipts.mkdir()
    (receipts / "run-1.json").write_text(
        json.dumps(
            {
                "lane": LANE,
                "ticket": TICKET,
                "status": "done",
                "exit_code": 0,
                "run_id": "run-1",
            }
        )
    )
    (tmp_path / SCHEDULE_NODE).mkdir()
    (tmp_path / SCHEDULE_NODE / "overlay.yaml").write_text(
        yaml.safe_dump(
            {
                "job_id": "lane_result_sweep",
                "run_interval_seconds": 300,
                "grace_seconds": 60,
                "window_seconds": window_seconds,
            }
        )
    )
    document = overlay(run_receipts={"directory_env": "TEST_RECEIPTS"})
    (tmp_path / SWEEP_NODE).mkdir()
    (tmp_path / SWEEP_NODE / "overlay.yaml").write_text(
        yaml.safe_dump(document.model_dump(mode="json"))
    )
    return {
        "ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path),
        "TEST_RECEIPTS": str(receipts),
    }


def _closing(ledger: InMemoryLedger) -> list[str]:
    return [t for t in ledger.lines if "closed-by=lane-result-sweep" in t]


def _tick(environ: dict[str, str], ledger: InMemoryLedger) -> int:
    return main([], environ=environ, clock=lambda: NOW, ledger=ledger, appender=ledger)


def test_tick_closes_a_finished_lanes_open_claim_once(tmp_path: Path) -> None:
    ledger = InMemoryLedger(
        [claim(LANE, NOW - timedelta(hours=2), TICKET) + " | worktree=none"]
    )
    environ = _environ(tmp_path)
    assert _tick(environ, ledger) == 0
    closing = _closing(ledger)
    assert len(closing) == 1
    assert " | TERMINAL | " in closing[0]
    assert f"lane={LANE}" in closing[0]
    assert _tick(environ, ledger) == 0
    assert len(_closing(ledger)) == 1


def test_window_comes_from_the_schedule_overlay(tmp_path: Path) -> None:
    ledger = InMemoryLedger(
        [claim(LANE, NOW - timedelta(hours=2), TICKET) + " | worktree=none"]
    )
    assert _tick(_environ(tmp_path, window_seconds=600), ledger) == 0
    assert _closing(ledger) == []


def test_missing_schedule_overlay_is_indeterminate_not_silent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = InMemoryLedger([])
    environ = {"ONEX_SKILL_OVERLAY_ROOTS": str(tmp_path)}
    assert _tick(environ, ledger) == 3
    assert "INDETERMINATE" in capsys.readouterr().err
