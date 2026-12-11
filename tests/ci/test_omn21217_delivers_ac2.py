# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-21217: contracts/OMN-21217.yaml delivers AC2 and reads as drift-free against the live ticket criteria.

The ticket carries AC3 (the omnidash form), which this repository's contract does not declare and this change does
not prove. Without a ``delivers`` field the dod-verify criteria-drift check reads AC3 as an ADDED criterion and
refuses the contract, so every required check that waits for repo evidence stays red. The live criteria below are
the ticket text as read on 2026-12-11.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)

pytestmark = pytest.mark.unit

CONTRACT_PATH = Path(__file__).resolve().parents[2] / "contracts" / "OMN-21217.yaml"
LIVE_CRITERIA = (
    "- [ ] AC1: a hosted credential created with two models projects them in the order given, and two replaces carrying the same expected_version apply one and refuse the other -- falsifier: uv run pytest on a tenant-credential test that creates \\[a, b\\], issues two replaces with one version, and asserts exactly one applied list",
    "- [ ] AC2: the hosted router tries a tenant key's models in the order stored and never a model outside the list or a house backend -- falsifier: uv run pytest on an overlay routing test with \\[a, b\\] where a fails retryably, asserting the next attempt is b on the same key",
    "- [ ] AC3: the omnidash Credentials page's credential form submits the picked models in order and blocks a submit with none -- falsifier: npx vitest run on an omnidash form test under tests/pages/local asserting the payload's models order and the blocked empty submit",
    "- [ ] AC4: every onex.snapshot exposure in omnimarket's node contracts declares its own cleanup.policy on that same exposure item, compact everywhere except node_projection_consumer_flow, which keeps compact,delete -- falsifier: uv run pytest tests/test_omn21217_snapshot_exposure_cleanup_policy.py, which walks every node contract and fails on any onex.snapshot exposure with no cleanup.policy on that item, and does not accept a policy on a sibling item",
    "- [ ] AC5: the composed-runtime-boot job proves the delegate-skill orchestrator joins on demand: it publishes one schema-valid delegate-skill request that is refused before dispatch, and requires a live orchestrator consumer group and that request's own refusal terminal (refused_before_dispatch, attempts_count 0), read committed -- falsifier: uv run pytest tests/unit/docker/test_composed_runtime_boot_delegate_probe_omn21279.py, which runs the step's own text against a stub broker and fails on a missing, aborted, uncommitted, dispatched or other-correlation terminal",
)
LIVE_DESCRIPTION = "## Acceptance criteria\n\n" + "\n".join(LIVE_CRITERIA)


def _load() -> dict[str, Any]:
    loaded = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    return loaded


def test_the_contract_delivers_only_ac2() -> None:
    assert _load()["delivers"] == ["AC2"]


def test_the_live_criteria_show_no_drift_against_the_contract() -> None:
    contract = _load()
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-21217", LIVE_DESCRIPTION)
    assert [(d.kind, d.label) for d in drift] == []


def test_a_contract_without_delivers_reads_ac3_as_added() -> None:
    """Positive control: removing the field brings the refusal back."""
    contract = _load()
    del contract["delivers"]
    pins = extract_criteria_pins(contract, contract["dod_evidence"])
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-21217", LIVE_DESCRIPTION)
    assert [d.label for d in drift] == ["AC3"]
