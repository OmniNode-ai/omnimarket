# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane bus helper is not a handler, and the ticket contract carries a hosted check (OMN-18954)."""

from __future__ import annotations

from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[3]
NODE = REPO / "src/omnimarket/nodes/node_morning_ground_state_orchestrator"


def _bound_modules() -> set[str]:
    contract = yaml.safe_load((NODE / "contract.yaml").read_text())
    bound = {contract["handler"]["module"]}
    for entry in contract["handler_routing"]["handlers"]:
        bound.add(entry["handler"]["module"])
    return {module.rsplit(".", 1)[-1] for module in bound}


def test_lane_bus_helper_is_not_a_handler_file_no_contract_binds() -> None:
    """A handler_*.py in handlers/ that no contract binds is refused by the canonical file shape ratchet."""
    assert not (NODE / "handlers/handler_morning_lab_work_lane.py").exists()
    assert (NODE / "handlers/lab_work_lane_bus.py").is_file()
    bound = _bound_modules()
    assert "handler_morning_lab_work_lane" not in bound


def test_ticket_contract_has_an_item_the_hosted_runner_verifies() -> None:
    """dod-verify refuses a contract whose every item is local_done_gate (0 of N verified)."""
    contract = yaml.safe_load((REPO / "contracts/OMN-18954.yaml").read_text())
    hosted = [
        item
        for item in contract["dod_evidence"]
        if item.get("execution_scope", "hosted_and_local") != "local_done_gate"
    ]
    assert hosted, "no dod_evidence item runs on the hosted runner"
