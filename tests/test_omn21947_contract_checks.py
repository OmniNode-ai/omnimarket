# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every pytest check of the OMN-21947 contract fits the repo-evidence per-check budget (OMN-21947 contract)."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[1]
_CONTRACT = _ROOT / "contracts" / "OMN-21947.yaml"


def _pytest_targets() -> list[tuple[str, str, list[str]]]:
    document = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    found: list[tuple[str, str, list[str]]] = []
    for item in document["dod_evidence"]:
        for check in item.get("checks", []):
            if check.get("check_type") != "test_passes":
                continue
            words = shlex.split(str(check["check_value"]))
            if "pytest" not in words:
                continue
            after = words[words.index("pytest") + 1 :]
            targets: list[str] = []
            skip_next = False
            for word in after:
                if skip_next:
                    skip_next = False
                    continue
                if word == "-k":
                    skip_next = True
                elif not word.startswith("-"):
                    targets.append(word)
            found.append((item["id"], str(check["check_value"]), targets))
    return found


@pytest.mark.unit
def test_omn21947_contract_has_pytest_checks() -> None:
    assert _pytest_targets()


@pytest.mark.unit
def test_omn21947_pytest_checks_never_collect_the_whole_tests_tree() -> None:
    # Collecting `tests` takes longer than the gate's 300 s per-check budget, so the check times out and dod-verify fails.
    for item_id, command, targets in _pytest_targets():
        assert targets, f"{item_id}: no pytest target in {command}"
        assert "tests" not in targets, f"{item_id}: {command}"
        assert "tests/" not in targets, f"{item_id}: {command}"


@pytest.mark.unit
def test_omn21947_pytest_check_targets_exist() -> None:
    for item_id, _command, targets in _pytest_targets():
        for target in targets:
            assert (_ROOT / target).exists(), f"{item_id}: {target} is not in the tree"
