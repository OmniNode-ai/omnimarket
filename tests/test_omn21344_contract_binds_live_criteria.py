# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""contracts/OMN-21344.yaml binds only the criteria the live ticket carries (AC1, AC2).

AC3 was deleted from the ticket, so the contract no longer declares it, delivers it, or binds an
item to it except through a typed retirement.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-21344.yaml"


def _document() -> dict[str, Any]:
    document = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    assert isinstance(document, dict)
    return document


def test_declares_only_the_live_criteria() -> None:
    declared = {
        criterion["id"]
        for requirement in _document().get("requirements", [])
        for criterion in requirement.get("acceptance", [])
    }
    assert declared == {"AC1", "AC2"}


def test_delivers_only_ac1() -> None:
    assert _document()["delivers"] == ["AC1"]


def test_ac3_binding_is_retired_not_carried() -> None:
    items = _document()["dod_evidence"]
    retired = {
        (r["item"], r["label"])
        for item in items
        for r in item.get("supersedes_ac_binding", [])
    }
    for item in items:
        if "AC3" in item.get("binds_ac", []):
            assert (item["id"], "AC3") in retired
