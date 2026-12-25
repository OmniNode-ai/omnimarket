# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The agent message exposure says who reads it (OMN-28387).

omnibase_infra's check exposure-reader-coverage reads every ``bus_backed: true`` exposure at the omnimarket commit it
pins. It knows omnidash components, omnidash local pages and status page slots. The agent message board is read by the
factory floor page, which is none of these, so the contract declares the check's opt-out and names that page. Recorded
refusal, omnibase_infra pin move of 2026-12-25:

    onex.snapshot.projection.agent-message.v1
      code:   no_reader

The check itself lives in omnibase_infra and its run there is the authority; this test keeps the declaration true.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[1] / "src" / "omnimarket" / "nodes"
TOPIC = "onex.snapshot.projection.agent-message.v1"
PAGE = "page/floor/index.html"


def _exposure() -> dict[str, Any]:
    contract = NODES / "node_projection_agent_message" / "contract.yaml"
    block = yaml.safe_load(contract.read_text())["projection_api"]
    assert isinstance(block, dict)
    assert block["topic"] == TOPIC
    return block


def test_agent_message_exposure_names_the_page_that_reads_it() -> None:
    block = _exposure()
    assert block["bus_backed"] is True, "hiding the exposure is no answer to the check"
    assert block.get("consumers") == "none"
    reason = block.get("consumers_reason", "")
    assert "node_factory_floor_publish_effect" in reason
    assert PAGE in reason


def test_agent_message_page_named_as_reader_reads_the_topic() -> None:
    reason = _exposure().get("consumers_reason", "")
    assert PAGE in reason
    page = NODES / "node_factory_floor_publish_effect" / PAGE
    assert TOPIC in page.read_text(encoding="utf-8")
