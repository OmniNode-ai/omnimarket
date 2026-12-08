# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The canonical-inference gate pins one omnibase_core commit, and it is a reachable one.

The pin 940d2f2 was dropped from every omnibase_core branch, so uv could not
resolve it and the gate failed for every pull request. The workflow and the
pre-commit hook must name the same commit, and not the unreachable one.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "canonical-inference-gate.yml"
PRE_COMMIT = ROOT / ".pre-commit-config.yaml"
UNREACHABLE = "940d2f2ab44d2f455a607926674b90ecbc9b74ba"  # pragma: allowlist secret
SHA = re.compile(r"omnibase_core\.git@([0-9a-f]{40})")


def _workflow_pins() -> set[str]:
    return set(SHA.findall(WORKFLOW.read_text()))


def test_workflow_uses_one_pin_and_not_the_unreachable_one() -> None:
    pins = _workflow_pins()
    assert len(pins) == 1
    assert UNREACHABLE not in pins


def test_pre_commit_hook_names_the_workflow_pin() -> None:
    text = PRE_COMMIT.read_text()
    block = text.split("check-canonical-inference")[0].rsplit("- repo:", 1)[1]
    rev = re.search(r"rev:\s*([0-9a-f]{40})", block)
    assert rev is not None
    assert {rev.group(1)} == _workflow_pins()
