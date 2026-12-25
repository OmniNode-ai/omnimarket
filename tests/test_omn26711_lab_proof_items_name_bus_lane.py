# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every lab-work item of contracts/OMN-26711.yaml names the dev bus lane, the workspace root and its own wait.

``onex lab-work run`` with no ``--bus-lane`` refuses to publish ("names no broker"), and with no
``--omnibase-path`` it cannot find the lane declaration, so an integration proof item without both
flags can never pass the local Done gate.

The verifier recognizes the lab-work command and uses its declared wait for the receipt.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.integration_proof_budget import (
    integration_proof_ceiling_s,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26711.yaml"
PROOF_ID = "dod-omn26711-integration-proof-bus-lane"


def _lab_work_commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in document["dod_evidence"]:
        for check in item.get("checks", []):
            value = check.get("check_value", "")
            if "lab-work run" in value:
                found.append((item["id"], value))
    return found


def _outer_arguments(command: str) -> list[str]:
    words = shlex.split(command)
    return words[: words.index("--")] if "--" in words else words


def _missing_flags(command: str) -> list[str]:
    outer = _outer_arguments(command)
    return [flag for flag in ("--bus-lane", "--omnibase-path") if flag not in outer]


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_contract_carries_the_integration_proof_item() -> None:
    ids = [item_id for item_id, _ in _lab_work_commands(_document())]
    assert PROOF_ID in ids


def test_every_lab_work_command_names_bus_lane_and_workspace_root() -> None:
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        assert not _missing_flags(command), (
            f"{item_id}: lab-work run lacks {_missing_flags(command)}"
        )


def test_integration_proof_declares_a_wait_above_the_plain_ceiling() -> None:
    commands = _lab_work_commands(_document())
    assert commands
    for item_id, command in commands:
        ceiling = integration_proof_ceiling_s(command)
        assert ceiling is not None, (
            f"{item_id}: the verifier sees no integration-proof ceiling"
        )
        assert ceiling > 30.0, item_id
        outer = _outer_arguments(command)
        assert "--timeout" in outer, item_id
        timeout_index = outer.index("--timeout")
        assert outer[timeout_index + 1 : timeout_index + 2] == ["600"], item_id


def test_check_rejects_a_command_without_bus_lane_or_workspace_root() -> None:
    bad = "onex lab-work run --repo R --kind test -- uv run pytest x"
    half = "onex lab-work run --bus-lane dev --repo R --kind test -- uv run pytest x"
    good = (
        "onex lab-work run --omnibase-path /w --bus-lane dev --repo R --kind test -- "
        "uv run pytest x"
    )
    assert _missing_flags(bad) == ["--bus-lane", "--omnibase-path"]
    assert _missing_flags(half) == ["--omnibase-path"]
    assert _missing_flags(good) == []
