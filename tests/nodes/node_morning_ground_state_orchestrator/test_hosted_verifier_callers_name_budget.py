# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every caller of ``--execution-audience hosted`` names the start budget.

A hosted ``dod_verify`` refuses with DISPATCH_BUDGET_NOT_DECLARED unless its own
environment carries ``DOD_VERIFY_START_BUDGET_S`` (the budget has no code default).
A caller that starts the hosted verifier without naming it holds every closable ticket.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[3] / "src" / "omnimarket"
#: the flag followed by the hosted audience, in a Python argv list or an argument string.
HOSTED_CALL = re.compile(
    r"""["']--execution-audience["']\s*,\s*["']hosted["']|--execution-audience hosted"""
)
BUDGET = re.compile(r"DOD_VERIFY_START_BUDGET_S|START_BUDGET_ENV")


def _hosted_callers() -> list[Path]:
    return sorted(p for p in SRC.rglob("*.py") if HOSTED_CALL.search(p.read_text()))


@pytest.mark.unit
def test_the_scan_finds_the_known_hosted_callers() -> None:
    names = {p.name for p in _hosted_callers()}
    assert {"effects.py", "handler_occ_replay.py"} <= names


@pytest.mark.unit
def test_every_hosted_verifier_caller_names_the_start_budget() -> None:
    unnamed = [
        str(p.relative_to(SRC))
        for p in _hosted_callers()
        if not BUDGET.search(p.read_text())
    ]
    assert unnamed == []
