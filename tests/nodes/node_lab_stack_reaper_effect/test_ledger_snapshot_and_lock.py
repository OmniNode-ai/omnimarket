# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The census-host snapshot script: the lane census and ticket inventory, no ledger.

The writer lock this file also covered left with the file read (OMN-26525); the file keeps its name
because an earlier ticket contract runs it by path.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from omnimarket.nodes.node_lab_stack_reaper_effect.handlers.handler_lab_stack_reaper import (
    SNAPSHOT_SCRIPT,
)

pytestmark = pytest.mark.unit


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", f"exec({SNAPSHOT_SCRIPT!r})", "no-such-ledger.md"],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_the_snapshot_script_prints_the_census_and_no_ledger_rows(
    tmp_path: Path,
) -> None:
    census = tmp_path / "census.yaml"
    census.write_text("lanes: {}\n", encoding="utf-8")
    done = _run({**os.environ, "ONEX_LANE_MANIFEST": str(census)})
    assert done.returncode == 0, done.stderr
    data = json.loads(done.stdout)
    assert sorted(data) == ["at", "census", "ticket_inventory"]
    assert data["ticket_inventory"] is None
    assert data["census"] == "lanes: {}\n"


def test_the_snapshot_script_refuses_without_a_census() -> None:
    env = {k: v for k, v in os.environ.items() if k != "ONEX_LANE_MANIFEST"}
    done = _run(env)
    assert done.returncode != 0
    assert not done.stdout.strip()
