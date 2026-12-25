# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lane report relay node: its contract and handler wiring, entirely offline."""

from __future__ import annotations

import importlib
import json
from pathlib import Path

import pytest

PKG = "omnimarket.nodes.node_lane_report_relay_effect"
handler = importlib.import_module(f"{PKG}.handlers.handler_lane_report_relay")
ModelLaneReportRelayRequest = importlib.import_module(
    f"{PKG}.models.model_lane_report_relay"
).ModelLaneReportRelayRequest
NodeLaneReportRelayEffect = importlib.import_module(PKG).NodeLaneReportRelayEffect
pytestmark = pytest.mark.unit

LANE = "deleg-exp-7"


def test_the_contract_names_the_node_and_its_handler():
    contract = json.loads(
        (Path(handler.__file__).resolve().parents[1] / "contract.yaml").read_text()
    )
    assert contract["name"] == "node_lane_report_relay_effect"
    assert contract["node_type"] == "EFFECT_GENERIC"
    assert contract["handler"]["module"] == handler.__name__
    assert contract["handler"]["class"] == "HandlerLaneReportRelay"
    assert contract["entrypoint"]["module"] == PKG


def test_a_bus_demand_validates_into_the_handlers_declared_request():
    """The runtime wiring reads the request model from handle()'s annotation and validates the wire dict into it."""
    import typing

    from pydantic import BaseModel

    hints = typing.get_type_hints(handler.HandlerLaneReportRelay.handle)
    assert hints["request"] is ModelLaneReportRelayRequest
    assert issubclass(ModelLaneReportRelayRequest, BaseModel)
    wire = {"lane": LANE, "host_name": "lab-a", "report_text": "the only copy"}
    result = handler.HandlerLaneReportRelay().handle(
        ModelLaneReportRelayRequest.model_validate(wire)
    )
    assert isinstance(result, BaseModel)
    assert result.error is None
    assert result.report_text == "the only copy\n"
