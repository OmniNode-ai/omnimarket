# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OMN-26656 proof checks each fit the verifier's per-check ceiling, and drop no test.

One check holding the twelve AC1 tests took 27 s to 29 s on a loaded lab host against the
verifier's 30 s ceiling, and ended CHECK_BUDGET_EXCEEDED, which the Done write read as a refused
check. The selection is split across checks; this test holds that no check selects more than the
cap, and that every test the single selection ran is still selected by some check.
"""

from __future__ import annotations

import re
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml
from _pytest.mark.expression import Expression

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts" / "OMN-26656.yaml"
UNIT = "tests/unit/delegation/test_response_contract_adds_code_checks_omn26656.py"
OWN_KEY = "tests/chains/local/test_chain_l12_own_key_never_leaves_provider_omn26656.py"
ORIGINAL_AC1_SELECTION = (
    "gate_refuses or gate_accepts or bus or local_path or checks_in_force"
)
MAX_TESTS_PER_CHECK = 5


def _test_names(path: str) -> list[str]:
    text = (ROOT / path).read_text(encoding="utf-8")
    return re.findall(r"^(?:async )?def (test_\w+)", text, flags=re.MULTILINE)


def _selected(expression: str, names: list[str]) -> set[str]:
    compiled = Expression.compile(expression)
    return {
        n
        for n in names
        if compiled.evaluate(lambda ident, n=n: ident.lower() in n.lower())
    }


def _selections(test_file: str) -> list[str | None]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    found: list[str | None] = []
    for item in document["dod_evidence"]:
        if not item["id"].startswith("dod-omn26656-ac1-accepted"):
            continue
        for check in item.get("checks", []):
            argv = shlex.split(check["check_value"])
            if test_file in argv:
                found.append(argv[argv.index("-k") + 1] if "-k" in argv else None)
    return found


def _all_selections(test_file: str) -> list[str | None]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    found: list[str | None] = []
    for item in document["dod_evidence"]:
        for check in item.get("checks", []):
            argv = shlex.split(check["check_value"])
            if argv[:3] == ["uv", "run", "pytest"] and test_file in argv:
                found.append(argv[argv.index("-k") + 1] if "-k" in argv else None)
    return found


def test_the_ac1_accepted_item_splits_the_selection_across_checks() -> None:
    selections = _selections(UNIT)
    names = _test_names(UNIT)
    assert len(selections) > 1
    for expression in selections:
        assert expression is not None
        assert len(_selected(expression, names)) <= MAX_TESTS_PER_CHECK, expression


def test_the_split_keeps_every_test_the_single_selection_ran() -> None:
    names = _test_names(UNIT)
    original = _selected(ORIGINAL_AC1_SELECTION, names)
    covered: set[str] = set()
    for expression in _selections(UNIT):
        assert expression is not None
        covered |= _selected(expression, names)
    assert original, "positive control: the original selection reads twelve tests"
    assert len(original) == 12
    assert original <= covered


def test_the_own_key_proof_runs_each_test_in_its_own_check() -> None:
    names = _test_names(OWN_KEY)
    selections = _all_selections(OWN_KEY)
    assert all(expression is not None for expression in selections), selections
    for expression in selections:
        assert expression is not None
        assert len(_selected(expression, names)) < len(names)
    covered: set[str] = set()
    for expression in selections:
        assert expression is not None
        covered |= _selected(expression, names)
    assert covered == set(names)


def test_check_flags_the_single_selection_as_over_the_cap() -> None:
    names = _test_names(UNIT)
    assert len(_selected(ORIGINAL_AC1_SELECTION, names)) > MAX_TESTS_PER_CHECK
