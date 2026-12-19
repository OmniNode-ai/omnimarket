# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070: every omninode-onex pin the contract still claims is the package's pin.

Some evidence items read packages/omninode-onex/pyproject.toml with fixed text. When a
later release moves those pins (0.0.5 to 0.0.6 in omnimarket#7660 and #7703), an item
that still claims the old text fails every run and can never pass again. It is retired
by a later item carrying the append-only ``supersedes_dod_evidence:<id>`` marker, never
edited. This test fails while any live item claims a pin the package does not have.

Failure modes it catches: a version bump that leaves an item claiming the old version or
an old dependency pin; a marker written before its target, which retires nothing under
the verifier's append-only rule, so the stale item still counts.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_CONTRACT = _REPO / "contracts" / "OMN-25070.yaml"
_PYPROJECT = _REPO / "packages" / "omninode-onex" / "pyproject.toml"
_MARKER = "supersedes_dod_evidence:"
_FIXED = re.compile(r"grep -qF '([^']+)' packages/omninode-onex/pyproject\.toml")
_PATTERN = re.compile(r"grep -qE '([^']+)' packages/omninode-onex/pyproject\.toml")


def _live(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Items not retired by a LATER item's marker (only a later item retires an earlier one)."""
    seen: set[str] = set()
    retired: set[str] = set()
    for item in items:
        marker = item.get("evidence_artifact")
        if isinstance(marker, str) and marker.startswith(_MARKER):
            target = marker[len(_MARKER) :]
            if target in seen:
                retired.add(target)
        seen.add(str(item.get("id")))
    return [item for item in items if item.get("id") not in retired]


def _stale_claims(items: list[dict[str, Any]], pyproject: str) -> list[str]:
    stale = []
    for item in _live(items):
        for check in item.get("checks") or []:
            value = str(check.get("check_value", ""))
            for claim in _FIXED.findall(value):
                if claim not in pyproject:
                    stale.append(f"{item['id']}: {claim}")
            for claim in _PATTERN.findall(value):
                if not re.search(claim, pyproject, re.MULTILINE):
                    stale.append(f"{item['id']}: {claim}")
    return stale


def test_every_live_pin_claim_is_the_packages_pin() -> None:
    items = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["dod_evidence"]
    stale = _stale_claims(items, _PYPROJECT.read_text(encoding="utf-8"))
    assert stale == [], (
        "these contract items claim omninode-onex pins the package no longer has; "
        "retire each with a later supersedes_dod_evidence item:\n  "
        + "\n  ".join(stale)
    )


def test_only_a_later_marker_retires_an_item() -> None:
    old = {
        "id": "old",
        "checks": [
            {
                "check_value": "grep -qF '\"omnimarket==0.4.345\"' "
                "packages/omninode-onex/pyproject.toml"
            }
        ],
    }
    marker = {"id": "new", "evidence_artifact": f"{_MARKER}old", "checks": []}
    pyproject = '"omnimarket==0.4.348"'
    assert _stale_claims([old], pyproject) == ['old: "omnimarket==0.4.345"']
    assert _stale_claims([old, marker], pyproject) == []
    assert _stale_claims([marker, old], pyproject) == ['old: "omnimarket==0.4.345"']
