# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26963 -- the ticket contract reads under the pinned repo-evidence verifier.

The repo-evidence caller installs its verifier from a fixed omnimarket dev-merge
tag, and that verifier parses ``contracts/OMN-26963.yaml`` with the omnibase_core of
its own lock. A top-level ``delivers`` key (omnibase_core#2428) is unknown to that
core and the contract model forbids extra keys, so the head verify step refuses the
whole contract. Until the caller's verifier-tag moves past a core that carries the
key, every acceptance criterion this contract leaves open is bound by its own
item and the contract declares no ``delivers``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[3] / "contracts" / "OMN-26963.yaml"


def _load() -> dict[str, Any]:
    data = yaml.safe_load(_CONTRACT.read_text())
    assert isinstance(data, dict)
    return data


def test_contract_declares_no_delivers_key() -> None:
    assert "delivers" not in _load()


def test_every_acceptance_criterion_is_bound_by_an_item() -> None:
    data = _load()
    labels = {a["id"] for req in data["requirements"] for a in req["acceptance"]}
    bound = {
        label for item in data["dod_evidence"] for label in item.get("binds_ac", [])
    }
    assert labels == {"AC1", "AC2", "AC3"}
    assert labels <= bound
