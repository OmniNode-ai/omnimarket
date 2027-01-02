# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The command the append handler is to be called by: declared, and nothing subscribes (OMN-28857)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

NODES = Path(__file__).resolve().parents[3] / "src/omnimarket/nodes"


def test_the_command_topic_is_declared_and_nothing_subscribes() -> None:
    contract = yaml.safe_load(
        (NODES / "node_commitment_writer_effect/contract.yaml").read_text()
    )
    assert contract["runtime_dispatch"]["command_topic"] == (
        "onex.cmd.omnimarket.commitment-append-requested.v1"
    )
    assert contract["event_bus"]["subscribe_topics"] == []
    assert contract["runtime_profiles"] == []
