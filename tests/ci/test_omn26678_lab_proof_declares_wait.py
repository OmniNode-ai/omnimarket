# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26678: the lab integration-proof item declares its own wait.

``onex lab-work run`` places a unit on a lab host and waits for the receipt, so it
outlasts the 30 s ceiling of a plain check. The verifier reads the command's own
``--timeout`` as the item's budget, but only when ``onex lab-work run`` is in command
position; behind ``uv run`` the command reads as a plain check and is killed at 30 s.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26678.yaml"
LAB_ITEM_ID = "dod-omn26678-integration-proof-lab"


def _lab_command() -> str:
    contract = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    item = next(i for i in contract["dod_evidence"] if i["id"] == LAB_ITEM_ID)
    return next(
        c["check_value"] for c in item["checks"] if "lab-work run" in c["check_value"]
    )


def test_command_behind_uv_run_declares_no_budget() -> None:
    """Known bad: behind uv run the command is a plain check on the 30 s ceiling."""
    bad = "uv run onex lab-work run --bus-lane dev --timeout 600 -- uv run pytest"
    assert integration_proof_ceiling_s(bad) is None


def test_contract_lab_item_declares_a_wait_above_the_plain_ceiling() -> None:
    """Known good: the contract's lab item is read as an integration proof."""
    ceiling = integration_proof_ceiling_s(_lab_command())
    assert ceiling is not None
    assert ceiling > 30.0


def test_contract_lab_item_names_workspace_root() -> None:
    """The lane declaration is read from the workspace root, never the environment."""
    assert "--omnibase-path" in _lab_command()
