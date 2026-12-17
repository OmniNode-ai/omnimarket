# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac-step surface node has a caller: a command topic, terminal events and a host unit (OMN-27737)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
NODES = REPO_ROOT / "src" / "omnimarket" / "nodes"
HANDLER_MODULE = (
    "omnimarket.nodes.node_mac_step_surface_effect.handlers.handler_mac_step_surface"
)


def _load(path: Path) -> dict[str, Any]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def _contract() -> dict[str, Any]:
    return _load(NODES / "node_mac_step_surface_effect" / "contract.yaml")


def test_contract_declares_command_topic_terminal_events_and_host_unit() -> None:
    contract = _contract()
    dispatch = contract["runtime_dispatch"]
    assert dispatch.get("addressable") is not False

    command_topic = dispatch["command_topic"]
    assert command_topic.startswith("onex.cmd.omnimarket.mac-step-surface")
    assert command_topic in contract["event_bus"]["subscribe_topics"]

    terminal_events = dispatch["terminal_events"]
    assert isinstance(terminal_events, dict)
    assert terminal_events
    for topic in terminal_events.values():
        assert topic.startswith("onex.evt.omnimarket.mac-step-surface")
        assert topic in contract["event_bus"]["publish_topics"]

    assert dispatch["host_unit"]["unit"] == "mac-step-surface"

    completed = "onex.evt.omnimarket.mac-step-surface-completed.v1"
    assert terminal_events["success"] == completed
    assert contract["terminal_event"] == completed
    assert contract["event_bus"]["publish_topics"] == [completed]


def test_entry_routes_record_step_and_surface_open_to_handler() -> None:
    routed = {
        entry["operation"]: entry["handler"]
        for entry in _contract()["handler_routing"]["handlers"]
    }
    for operation in ("record_step", "surface_open"):
        assert routed[operation]["module"] == HANDLER_MODULE
        assert routed[operation]["name"] == "HandlerMacStepSurface"


def test_host_unit_runs_a_module_of_the_node_on_a_schedule() -> None:
    registry = _load(NODES / "node_host_installer_registry_units" / "contract.yaml")
    unit = registry["units"]["mac-step-surface"]
    assert unit["schedule"]

    module = unit["module"]
    assert module.startswith("omnimarket.nodes.node_mac_step_surface_effect.")
    assert callable(importlib.import_module(module).main)


def test_bus_wired_node_does_not_claim_a_local_only_transport() -> None:
    """A node with a command topic is dispatched over the bus, so the runtime dogfood audit must not read it as local-only (OMN-27737)."""
    from omnimarket.handlers.runtime_invocation_checks import local_invocation_check

    contract = _contract()
    assert contract["event_bus"]["subscribe_topics"]
    is_local, error = local_invocation_check(contract)
    assert (is_local, error) == (False, "")
