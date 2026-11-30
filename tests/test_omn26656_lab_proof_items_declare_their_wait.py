# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every lab-work item of contracts/OMN-26656.yaml declares its own wait.

The verifier reads ``onex lab-work run`` in command position, with its own ``--timeout``, as an
integration proof with a budget above the plain-check ceiling. Behind ``uv run`` the command read
as a plain check and was killed at 30 s, so both lab proofs of this ticket never reached a verdict.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26656.yaml"


def _lab_work_commands() -> list[tuple[str, str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if "lab-work run" in check.get("check_value", "")
    ]


def test_known_bad_uv_run_prefix_declares_no_budget() -> None:
    bad = "uv run --frozen onex lab-work run --bus-lane dev --timeout 600 -- uv run pytest x"
    assert integration_proof_ceiling_s(bad) is None


def test_every_lab_work_item_declares_a_wait_above_the_plain_ceiling() -> None:
    commands = _lab_work_commands()
    assert len(commands) == 2
    for item_id, command in commands:
        ceiling = integration_proof_ceiling_s(command)
        assert ceiling is not None, item_id
        assert ceiling > 30.0, item_id
        assert "--timeout 600" in command, item_id
