# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-26905.yaml binds its unit item to a declared ticket criterion.

The repo-evidence must-fail control counts only checks that carry ``binds_ac``; an unbound item reads
"zero bound checks; nothing is bound, so nothing can fail". The declared criterion text is the live
ticket's own line, verbatim.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-26905.yaml"
UNIT_ITEM = "dod-omn26905-host-row-extra-model-ports"
AC1_LINE = (
    "AC1: the delegation routing declaration carries Qwen4-35B-A3B as an ordinary "
    "(not pin-only) local rung on dev, reached at the PC's Tailscale address -- "
    "falsifier: the rendered dev routing has no rung for it, or marks it explicit_pin_only"
)


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _declared_criteria(document: dict[str, Any]) -> dict[str, str]:
    return {
        criterion["id"]: criterion["statement"]
        for requirement in document.get("requirements", [])
        for criterion in requirement.get("acceptance", [])
    }


def test_unit_item_binds_a_declared_criterion() -> None:
    document = _document()
    item = next(i for i in document["dod_evidence"] if i["id"] == UNIT_ITEM)
    bound = set(item.get("binds_ac", []))
    assert bound
    assert bound <= set(_declared_criteria(document))


def test_declared_ac1_is_the_live_ticket_line() -> None:
    assert _declared_criteria(_document()).get("AC1") == AC1_LINE
