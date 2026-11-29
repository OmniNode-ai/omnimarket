# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lab-work item of contracts/OMN-26594.yaml names nothing a lab host refuses.

The item opened with an ``env`` prefix on both sides of ``--`` and named no bus lane, so the local
Done gate ran ``env`` against an ``onex`` it could not find (exit 127) and the lab host refuses ``env``
as an inner executable (exit 70).
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_lab_work_unit_effect.handlers.handler_lab_work_unit_effect import (
    DEFAULT_ALLOWED_EXECUTABLES,
)

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26594.yaml"
PROOF_ID = "dod-omn26594-integration-proof"


def _commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    return [
        (item["id"], check["check_value"])
        for item in document["dod_evidence"]
        for check in item.get("checks", [])
        if "lab-work run" in check.get("check_value", "")
    ]


def _problems(command: str) -> list[str]:
    words = shlex.split(command)
    inner = words[words.index("--") + 1]
    found = []
    if words[0] == "env":
        found.append("outer env prefix")
    if inner not in DEFAULT_ALLOWED_EXECUTABLES:
        found.append(f"inner executable {inner}")
    if "--bus-lane" not in words:
        found.append("no --bus-lane")
    return found


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_the_proof_item_is_a_lab_work_item() -> None:
    assert PROOF_ID in [item_id for item_id, _ in _commands(_document())]


def test_every_lab_work_item_is_runnable() -> None:
    commands = _commands(_document())
    assert commands
    for item_id, command in commands:
        assert _problems(command) == [], item_id


def test_check_rejects_the_env_prefixed_command() -> None:
    bad = "env A=1 onex lab-work run --kind test -- env A=1 uv run pytest x"
    assert _problems(bad) == [
        "outer env prefix",
        "inner executable env",
        "no --bus-lane",
    ]


def test_every_lab_work_item_opens_with_uv_so_the_gate_resolves_it() -> None:
    """The Done gate resolves a command's first word on its own PATH; a bare ``onex`` is not on it.

    The local Done gate failed the item INVALID_CHECK_VALUE_NOT_A_COMMAND before it ran; ``uv`` resolves.
    """
    commands = _commands(_document())
    assert commands
    for item_id, command in commands:
        assert shlex.split(command)[:4] == ["uv", "run", "--frozen", "onex"], item_id


def test_the_proof_item_fits_gate_budget_with_a_short_placement_window() -> None:
    """The verifier kills a check at 30 s; the default placement listen window alone cost most of that."""
    command = dict(_commands(_document()))[PROOF_ID]
    words = shlex.split(command)
    assert "--window" in words
    assert float(words[words.index("--window") + 1]) <= 3
