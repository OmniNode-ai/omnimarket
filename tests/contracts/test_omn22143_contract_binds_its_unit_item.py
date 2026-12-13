# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-22143.yaml binds its own overlay item to a declared criterion.

The repo-evidence must-fail control counts only checks that carry ``binds_ac``; an unbound item reads
"zero bound checks; nothing is bound, so nothing can fail".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-22143.yaml"
UNIT_ITEM = "dod-omn22143-overlay-declares-standing-tickets"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def _declared_criteria(document: dict[str, Any]) -> set[str]:
    return {
        criterion["id"]
        for requirement in document.get("requirements", [])
        for criterion in requirement.get("acceptance", [])
    }


def test_unit_item_binds_a_declared_criterion() -> None:
    document = _document()
    item = next(i for i in document["dod_evidence"] if i["id"] == UNIT_ITEM)
    bound = set(item.get("binds_ac", []))
    assert bound
    assert bound <= _declared_criteria(document)
