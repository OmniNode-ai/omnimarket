# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host timer of the hook cloud forwarder is retired (OMN-27051 AC9).

The Kubernetes Deployment hook-forward forwards the hook events, so the registry units table declares no host unit
for node_hook_cloud_forward_effect and the node's contract names the Deployment as what starts it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.node_start_reading import installer_units, read_node_start
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
NODE = "node_hook_cloud_forward_effect"
DEPLOYMENT = "hook-forward"


def _read(path: str) -> str | None:
    target = REPO_ROOT / path
    return target.read_text(encoding="utf-8") if target.is_file() else None


def test_no_registry_unit_runs_the_forwarder_on_a_host() -> None:
    units = load_units()
    assert "hook-cloud-forward-systemd" not in units
    assert [n for n, u in units.items() if NODE in str(u.get("module", ""))] == []
    assert [
        n for n, u in units.items() if u.get("label") == "onex-hook-cloud-forward"
    ] == []


def test_the_forwarder_contract_names_the_deployment_as_its_start() -> None:
    contract = yaml.safe_load(_read(f"src/omnimarket/nodes/{NODE}/contract.yaml") or "")
    dispatch = contract["runtime_dispatch"]
    assert "host_unit" not in dispatch
    assert DEPLOYMENT in dispatch["external_trigger"]

    start = read_node_start(NODE, contract, installer_units(_read), _read)

    assert "on_demand" in start.holds
    assert start.problems == ()
