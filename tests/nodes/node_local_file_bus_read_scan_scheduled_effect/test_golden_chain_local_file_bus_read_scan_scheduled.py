# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain of the local-file bus-read scan on the runtime schedule (OMN-26316): tick in, run event out."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick

from omnimarket.nodes.node_local_file_bus_read_scan_scheduled_effect.handlers.handler_local_file_bus_read_scan_scheduled import (
    HandlerLocalFileBusReadScanScheduled,
)

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[3]
BASELINE = (
    REPO_ROOT / "src/omnimarket/nodes/node_local_file_bus_read_scan_effect/ratchet.txt"
)
# The marker name is spelled in pieces so this file never matches the scan it tests.
LEDGER_NAME = "ROLLING_WORK_" + "LEDGER"


def _tick(at: datetime) -> ModelRuntimeTick:
    return ModelRuntimeTick(
        now=at,
        tick_id=uuid4(),
        sequence_number=1,
        scheduled_at=at,
        correlation_id=uuid4(),
        scheduler_id="runtime-fixture",
        tick_interval_ms=1000,
    )


def test_golden_chain_scheduled_run_completes_on_the_committed_tree_and_fails_on_a_new_reader(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 12, 13, 4, 0, tzinfo=UTC)
    ok = HandlerLocalFileBusReadScanScheduled(root=REPO_ROOT).handle(_tick(now))
    assert ok is not None
    assert ok.outcome == "completed", ok
    # a second tick inside the interval does nothing
    handler = HandlerLocalFileBusReadScanScheduled(root=REPO_ROOT)
    assert handler.handle(_tick(now)) is not None
    assert handler.handle(_tick(now)) is None
    target = tmp_path / "src/omnimarket/a.py"
    target.parent.mkdir(parents=True)
    target.write_text(f"'{LEDGER_NAME}'\n", encoding="utf-8")
    root = tmp_path
    bad = HandlerLocalFileBusReadScanScheduled(root=root, baseline=BASELINE).handle(
        _tick(now)
    )
    assert bad is not None
    assert bad.outcome == "failed"
    assert "src/omnimarket/a.py" in bad.detail


def test_scheduled_contract_publishes_the_schedule_run_event() -> None:
    contract = yaml.safe_load(
        (
            REPO_ROOT
            / "src/omnimarket/nodes/node_local_file_bus_read_scan_scheduled_effect/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    run_topic = "onex.evt.omnimarket.schedule-run.v1"
    assert contract["terminal_event"] == run_topic
    assert run_topic in contract["event_bus"]["publish_topics"]
