# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The OMN-26656 eval-loop item runs as one check per test file, so each fits the verifier ceiling.

The three files in one check took 35 s of summed wall time on a host at load 21 against the
verifier's 30 s per-check ceiling, and the item ended CHECK_BUDGET_EXCEEDED, which blocks the Done
write. Each file alone takes 7 s to 18 s. This test holds that the item names each file in its
own check and drops none.
"""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "OMN-26656.yaml"
ITEM = "dod-omn26656-eval-loop-real-check-and-context"
FILES = {
    "tests/nodes/node_code_eval_trial_orchestrator/test_code_eval_suite_admission.py",
    "tests/nodes/node_code_eval_trial_orchestrator/test_code_draft_hidden_check_never_sent.py",
    "tests/nodes/node_lab_work_unit_effect/test_code_draft_kind.py",
}


def _per_check_files() -> list[set[str]]:
    document: dict[str, Any] = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))
    item = next(i for i in document["dod_evidence"] if i["id"] == ITEM)
    return [
        {a for a in shlex.split(c["check_value"]) if a.endswith(".py")}
        for c in item["checks"]
    ]


def test_each_check_selects_exactly_one_test_file() -> None:
    assert all(len(files) == 1 for files in _per_check_files())


def test_no_test_file_is_dropped() -> None:
    assert set().union(*_per_check_files()) == FILES
