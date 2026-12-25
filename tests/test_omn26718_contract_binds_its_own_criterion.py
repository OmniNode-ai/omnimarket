# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-26718.yaml binds its unit item to a declared or typed-retired criterion.

The repo-evidence must-fail control counts only checks that carry ``binds_ac``; an unbound item reads
"zero bound checks; nothing is bound, so nothing can fail".
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26718.yaml"
UNIT_ITEM = "dod-omn26718-dirty-clone-names-paths"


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


def _retired_criteria(document: dict[str, Any], item_id: str) -> set[str]:
    return {
        retired["label"]
        for item in document["dod_evidence"]
        for retired in item.get("supersedes_ac_binding", [])
        if retired["item"] == item_id
    }


def _unit_item(document: dict[str, Any]) -> dict[str, Any]:
    return next(item for item in document["dod_evidence"] if item["id"] == UNIT_ITEM)


def test_unit_item_binds_a_declared_criterion() -> None:
    document = _document()
    bound = set(_unit_item(document).get("binds_ac", []))
    assert bound
    assert bound <= _declared_criteria(document) | _retired_criteria(
        document, UNIT_ITEM
    )
