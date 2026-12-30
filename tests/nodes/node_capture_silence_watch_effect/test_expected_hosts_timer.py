# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The contract names the host timer that starts the node, and that timer's call still gives all three (OMN-28247)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from tests.nodes.node_capture_silence_watch_effect.join_runner import (
    drive,
    evaluation_of,
)
from tests.nodes.node_capture_silence_watch_effect.support import (
    Database,
    check_sends,
    hosts,
)

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"
NODE = "node_capture_silence_watch_effect"


def test_timer_start_is_declared(tmp_path: Path) -> None:
    contract = yaml.safe_load((NODES / NODE / "contract.yaml").read_text())
    units = yaml.safe_load(
        (NODES / "node_host_installer_registry_units/contract.yaml").read_text()
    )
    dispatch = contract["runtime_dispatch"]
    assert "host_unit" in dispatch, "the contract names no host timer"
    unit = dispatch["host_unit"]["unit"]
    declared = next(
        block[unit]
        for block in units.values()
        if isinstance(block, dict) and unit in block
    )
    assert declared["module"] == (
        f"omnimarket.nodes.{NODE}.runtime_capture_silence_watch_tick"
    )
    assert dispatch["external_trigger"]
    assert dispatch["command_topic"] in contract["event_bus"]["subscribe_topics"]
    assert contract["lab_proof_surface"]["runs_by"] == "host_unit"

    database = (
        Database()
        .hook(("tally-wren", 10), ("harbor-finch", 259200))
        .ledger(("ledger-writer", 5))
    )
    run = drive(tmp_path, "timer", database.dsn, hosts(("harbor-finch",)))
    assert run["code"] == 0, run["stderr"][-600:]
    assert run["last_run"]["node_exit_code"] == 2
    assert run["connects"] == 0
    sends = [(topic, payload) for topic, payload in run["sends"]]
    evaluation = evaluation_of(run)
    check_sends(evaluation, sends)
    assert [d.actor for d in evaluation.deliveries] == ["harbor-finch"]
