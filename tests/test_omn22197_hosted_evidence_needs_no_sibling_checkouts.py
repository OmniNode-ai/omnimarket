# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No hosted check of contracts/OMN-22197.yaml needs a sibling repository checkout.

The contract topic graph reads the contracts of omniclaude and omniintelligence, so its CLI refuses to run
without CONTRACT_GRAPH_CHECKOUT_ROOT pointing at checkouts of both. The hosted repo-evidence dod-verify job
holds only this repository, so a bound check that runs the CLI there exits 1 ("Contract graph is INCOMPLETE")
and the pull request stays red. The ci.yml topic-graph job checks out both repositories and keeps that gate.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-22197.yaml"
SIBLING_CHECKOUT_MARKERS = ("contract_topic_graph", "CONTRACT_GRAPH_CHECKOUT_ROOT")


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _hosted_commands(document: dict[str, Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for item in document["dod_evidence"]:
        if item.get("execution_scope") == "local_done_gate":
            continue
        for check in item.get("checks", []):
            found.append((item["id"], check.get("check_value", "")))
    return found


def test_hosted_checks_exist() -> None:
    assert _hosted_commands(_document())


def test_no_hosted_check_needs_a_sibling_checkout() -> None:
    for item_id, command in _hosted_commands(_document()):
        for marker in SIBLING_CHECKOUT_MARKERS:
            assert marker not in command, f"{item_id} needs a sibling checkout"


def test_detector_flags_the_recorded_failing_command() -> None:
    recorded = (
        "env CONTRACT_GRAPH_CHECKOUT_ROOT=.contract-graph-checkouts uv run python -m "
        "omnimarket.validators.contract_topic_graph --scope omnimarket"
    )
    assert any(marker in recorded for marker in SIBLING_CHECKOUT_MARKERS)


def test_own_hosted_item_binds_a_declared_criterion() -> None:
    document = _document()
    declared = {
        ac["id"] for req in document["requirements"] for ac in req["acceptance"]
    }
    bound = {
        ac
        for item in document["dod_evidence"]
        if item.get("execution_scope") != "local_done_gate"
        for ac in item.get("binds_ac", [])
    }
    assert bound
    assert bound <= declared
