# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474: the lab integration-proof item of the contract names a resolvable command.

The ticket-contract prerequisite check judges every command check of the contract on the hosted
runner, where a bare ``onex`` is no resolvable executable (``INVALID_CHECK_VALUE_NOT_A_COMMAND``) and
the ``lint-group-3`` job fails. The item's command therefore starts with ``env``, as OMN-26660's does.
"""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-27474.yaml"
ITEM_ID = "dod-omn27474-integration-proof-lab"


def first_token(command: str) -> str:
    return shlex.split(command)[0]


def proof_command(contract: dict[str, object]) -> str:
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    item = next(i for i in items if i["id"] == ITEM_ID)
    return str(item["checks"][0]["check_value"])


def test_the_integration_proof_command_starts_with_a_resolvable_executable() -> None:
    command = proof_command(yaml.safe_load(CONTRACT.read_text()))
    assert first_token(command) == "env"
    assert "onex lab-work run" in command


def test_known_bad_a_bare_onex_command_is_caught() -> None:
    bad = "onex lab-work run --bus-lane dev -- uv run pytest -q"
    assert first_token(bad) == "onex"
    assert first_token(bad) != "env"
