# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""OMN-26725: the receipt-gate pin declares the verifier's start-command budget.

The omnimarket verifier the caller names refuses with DISPATCH_BUDGET_NOT_DECLARED
unless DOD_VERIFY_START_BUDGET_S (540 s) is in its environment. The omnibase_core
receipt gate first exports it at dev-20261201095312-8d3e8407c315; the earlier pin
(dev-20261122081426-c5dc44467b01) does not, so repo-evidence / dod-verify failed at
the head-verify step. The caller must pin that tag or a later one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from tests.ci.receipt_gate_pin import RECEIPT_GATE_PIN_TAG, RECEIPT_GATE_REUSABLE

pytestmark = pytest.mark.unit

CALLER_PATH = (
    Path(__file__).resolve().parents[2]
    / ".github"
    / "workflows"
    / "call-repo-evidence-gate.yml"
)
FIRST_TAG_WITH_START_BUDGET = "dev-20261201095312-8d3e8407c315"
_TAG = re.compile(r"^dev-(?P<stamp>[0-9]{14})-[0-9a-f]{12}$")


def _stamp(tag: str) -> int:
    match = _TAG.fullmatch(tag)
    assert match is not None, f"{tag!r} is not an omnibase_core dev-merge tag"
    return int(match.group("stamp"))


def test_caller_pins_a_receipt_gate_that_declares_the_start_budget() -> None:
    uses = yaml.safe_load(CALLER_PATH.read_text(encoding="utf-8"))["jobs"][
        "repo-evidence"
    ]["uses"]
    reusable, _, tag = uses.partition("@")
    assert reusable == RECEIPT_GATE_REUSABLE
    assert _stamp(tag) >= _stamp(FIRST_TAG_WITH_START_BUDGET), (
        f"receipt-gate pin {tag} predates {FIRST_TAG_WITH_START_BUDGET}, the first "
        "tag that exports DOD_VERIFY_START_BUDGET_S"
    )
    assert tag == RECEIPT_GATE_PIN_TAG


def test_stamp_reader_refuses_the_old_pin_and_admits_the_first_budget_tag() -> None:
    assert _stamp("dev-20261122081426-c5dc44467b01") < _stamp(
        FIRST_TAG_WITH_START_BUDGET
    )
    assert _stamp(FIRST_TAG_WITH_START_BUDGET) >= _stamp(FIRST_TAG_WITH_START_BUDGET)
    with pytest.raises(AssertionError):
        _stamp("dev-2026120109531-8d3e8407c315")
