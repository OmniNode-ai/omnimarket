# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The announcement carries the contract's own ``mcp`` block (OMN-15920)."""

from pathlib import Path

import pytest
from omnibase_core.models.events.contract_registration.model_node_announcement import (
    ModelNodeAnnouncement,
)

from omnimarket.nodes.node_package_announce_effect.announce_step0 import (
    AnnounceStep0,
)
from tests.nodes.node_package_announce_effect.helper_announce_buses import (
    AnnounceTestBindings,
    make_overlay,
)
from tests.nodes.node_package_announce_effect.helper_announce_site import (
    contract_text,
    write_package,
)

_MCP_BLOCK = b"""mcp:
  expose: true
  tools:
    - tool_name: "fixture_tool"
      description: "A fixture tool."
      timeout_seconds: 30
      input_model: "fixture_pkg.models.ModelIn"
      output_model: "fixture_pkg.models.ModelOut"
      command_topic: "onex.cmd.fixture.fixture-tool.v1"
      completed_topic: "onex.evt.fixture.fixture-tool-completed.v1"
      failed_topic: "onex.evt.fixture.fixture-tool-failed.v1"
"""


@pytest.mark.unit
async def test_announcement_fills_mcp_from_the_contract_mcp_section(
    site: Path, bindings: AnnounceTestBindings, bus_binding: str
) -> None:
    with_mcp = contract_text("fixture_mcp", handler_module="fixture_pkg.h") + _MCP_BLOCK
    without = contract_text("fixture_plain", handler_module="fixture_pkg.h2")
    write_package(
        site,
        "fixture-pkg",
        "1.0.0",
        {"fixture_mcp": with_mcp, "fixture_plain": without},
    )
    await AnnounceStep0(
        overlay=make_overlay(bus_binding), bindings=bindings.registry
    ).run()

    by_name = {
        r.entity_id: r
        for r in (
            ModelNodeAnnouncement.model_validate_json(value)
            for _, _, value in bindings.last_bus.published
        )
    }
    carried = by_name["fixture_mcp"].mcp
    assert carried is not None, "falsifier: the announcer dropped the mcp block"
    assert carried.expose is True
    assert [t.tool_name for t in carried.tools] == ["fixture_tool"]
    assert carried.tools[0].command_topic == "onex.cmd.fixture.fixture-tool.v1"
    assert by_name["fixture_plain"].mcp is None
