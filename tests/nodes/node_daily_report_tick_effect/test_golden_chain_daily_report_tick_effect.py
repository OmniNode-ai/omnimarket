# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain and error chain of the daily report tick over the in-memory bus (OMN-27562)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_daily_report_tick_effect as node_package
from omnimarket.nodes.node_daily_report_tick_effect.models.model_daily_report_tick import (
    ModelDailyReportTickResult,
)
from tests.runtime_local_compat import RuntimeLocal

pytestmark = pytest.mark.unit
NODE_DIR = Path(node_package.__file__).parent
NOW = "2026-12-14T18:30:00Z"


async def _run(tmp_path: Path, payload: dict[str, Any]) -> RuntimeLocal:
    input_path = tmp_path / "request.json"
    input_path.write_text(json.dumps(payload))
    runtime = RuntimeLocal(
        workflow_path=NODE_DIR / "contract.yaml",
        input_path=input_path,
        state_root=tmp_path / "state",
        backend_overrides={"event_bus": "inmemory"},
        timeout=30,
    )
    await runtime.run_async()
    return runtime


def _terminal_status(tmp_path: Path) -> str:
    record = json.loads((tmp_path / "state" / "workflow_result.json").read_text())
    return str(record["terminal_payload"]["status"])


@pytest.mark.asyncio
async def test_golden_chain_writes_today_over_the_bus_and_publishes_terminal(
    tmp_path: Path,
) -> None:
    root = tmp_path / "registry"
    (root / "alpha" / ".git").mkdir(parents=True)
    runtime = await _run(tmp_path, {"registry_root": str(root), "now": NOW})
    result = runtime.handler_result
    assert isinstance(result, ModelDailyReportTickResult)
    assert (result.state, result.exit_code, result.date) == ("OK", 0, "2026-12-14")
    report = (
        root / ".claude_scratch" / "reports" / "better-than-yesterday-2026-12-14.md"
    )
    assert report.read_text(encoding="utf-8") == result.report_text
    assert _terminal_status(tmp_path) == "success"
    fields = result.model_dump()
    assert fields["log_line"].startswith("daily-report: 2026-12-14 wrote")
    assert fields["error_message"] in ("", None)
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    assert contract["event_bus"]["publish_topics"] == [
        "onex.evt.omnimarket.daily-report-tick-completed.v1"
    ]


@pytest.mark.asyncio
async def test_error_chain_missing_root_is_exit_2_and_a_failure_event(
    tmp_path: Path,
) -> None:
    runtime = await _run(
        tmp_path, {"registry_root": str(tmp_path / "nope"), "now": NOW}
    )
    result = runtime.handler_result
    assert isinstance(result, ModelDailyReportTickResult)
    assert (result.status, result.state, result.exit_code) == ("failure", "REFUSED", 2)
    assert "registry_root is not a directory" in result.model_dump()["error_message"]
    assert _terminal_status(tmp_path) == "failure"
