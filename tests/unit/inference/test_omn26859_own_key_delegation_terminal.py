# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The recorded own-key delegation terminal names the answering model (OMN-26859).

The fixture is the terminal of one house-tenant own-key delegation run on the dev
host at the branch head, after the install's own key was placed in the dev secret
store. Before the change the same run ended ``byok-model-unresolved``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.handlers.routing.local_byok_route import BYOK_MODEL_UNRESOLVED
from omnimarket.inference import local_byok_credential_adapter as credentials
from tests.unit.inference.test_omn26859_fixture_key_never_shadows_install_key import (
    _seed,
)

pytestmark = pytest.mark.unit

_TERMINAL = (
    Path(__file__).resolve().parents[2]
    / "fixtures"
    / "omn26859"
    / "own_key_delegation_terminal.json"
)


def test_terminal_reached_final_status_naming_the_answering_model(
    tmp_path: Path,
) -> None:
    # The 12:07:02Z store: a newer model-less tenant row beside the install key.
    # The route composer takes its model from this resolve, so the model it
    # resolves is the one the terminal names (unresolved on the unfixed code).
    db, _ = _seed(tmp_path)
    resolved = credentials.resolve_local_byok_credential_model("openrouter", db_path=db)
    terminal = json.loads(_TERMINAL.read_text(encoding="utf-8"))
    assert terminal["status"] == "completed"
    assert terminal["quality_gate_passed"] is True
    assert terminal["terminal_failure_reason"] is None
    assert terminal["model_name"]
    assert terminal["model_name"] != BYOK_MODEL_UNRESOLVED
    assert resolved == terminal["model_name"]


def test_five_whys_chain_cites_a_reading_for_every_why(tmp_path: Path) -> None:
    chain = (_TERMINAL.parent / "five_whys.md").read_text(encoding="utf-8")
    whys = [
        line
        for line in chain.splitlines()
        if line[:3] in {"1. ", "2. ", "3. ", "4. ", "5. "}
    ]
    readings = [
        line for line in chain.splitlines() if line.strip().startswith("Reading: ")
    ]
    assert len(whys) == 5
    assert len(readings) == 5
    assert all(len(line.strip()) > len("Reading: ") + 40 for line in readings)
    # The chain's third why claims the newest model-less row is what resolved;
    # reproduce the store it cites and read what the resolver now returns.
    db, real = _seed(tmp_path)
    assert (
        credentials.resolve_local_byok_credential_ref("openrouter", db_path=db) == real
    )
