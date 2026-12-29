# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_versions_row_delivery_compute: what its contract declares and what its one handler takes (OMN-28582)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.enums.enum_versions_row_delivery import DeliveryState
from omnimarket.nodes import node_versions_row_delivery_compute

pytestmark = pytest.mark.unit


def _contract() -> dict[str, Any]:
    package = Path(str(node_versions_row_delivery_compute.__file__)).parent
    loaded = yaml.safe_load((package / "contract.yaml").read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_declares_one_command_and_one_decided_event() -> None:
    bus = _contract()["event_bus"]
    assert bus["subscribe_topics"] == [
        "onex.cmd.omnimarket.versions-row-delivery-requested.v1"
    ]
    assert bus["publish_topics"] == [
        "onex.evt.omnimarket.versions-row-delivery-decided.v1"
    ]


def test_the_contract_names_a_handler_with_a_handle_method() -> None:
    (route,) = _contract()["handler_routing"]["handlers"]
    module = importlib.import_module(route["handler"]["module"])
    handler = getattr(module, route["handler"]["name"])
    assert callable(handler().handle)


def test_the_states_are_the_eight_of_the_criterion() -> None:
    assert [state.value for state in DeliveryState] == [
        "accepted",
        "duplicate",
        "refused",
        "unknown_outcome",
        "no_command",
        "no_version_lines",
        "no_host_name",
        "not_attempted",
    ]
