# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26963: the arch-lint topic rule accepts the digits the canonical topic grammar allows.

``pr-arch-review.yml``'s Rule 5 (ARCH-TOPIC-002) flags a ``contract.yaml`` line naming an ``onex.`` topic that does not
match its convention pattern. The pattern's name segments were ``[a-z_-]+``, with no digits, while every canonical topic
validator (omnibase_core ``topics.py`` and ``util_topic_suffix``, ``node_contract_sweep``) allows ``[a-z0-9-]``. The C16
check command ``onex.cmd.platform.c16-receipt-identity-check.v1`` is fixed by the merged consumer and holds a digit, so the
rule refused a topic the platform defines. This runs the workflow's own Rule 5 pattern, extracted from the committed YAML,
with ``grep``: a topic with a digit passes (the known good), a malformed topic is still flagged (the known bad).
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any, cast

import pytest
import yaml

_WORKFLOW = (
    Path(__file__).resolve().parents[3] / ".github" / "workflows" / "pr-arch-review.yml"
)


def _rule5_pattern() -> str:
    doc = cast("dict[str, Any]", yaml.safe_load(_WORKFLOW.read_text(encoding="utf-8")))
    steps = doc["jobs"]["arch-lint"]["steps"]
    script = next(s["run"] for s in steps if s.get("id") == "lint")
    match = re.search(
        r"grep -vE '(onex\\\.\(cmd\|evt\|dlq\|intent\|snapshot\)[^']+)'", script
    )
    assert match is not None, "Rule 5 pattern not found in the lint step"
    return match.group(1)


def _violations(tmp_path: Path, line: str) -> str:
    contract = tmp_path / "contract.yaml"
    contract.write_text(line + "\n", encoding="utf-8")
    result = subprocess.run(
        ["grep", "-vE", _rule5_pattern(), str(contract)],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout


@pytest.mark.unit
def test_topic_with_digits_in_its_name_is_not_a_violation(tmp_path: Path) -> None:
    line = "    - onex.cmd.platform.c16-receipt-identity-check.v1"
    assert _violations(tmp_path, line) == ""


@pytest.mark.unit
def test_malformed_topic_is_still_a_violation(tmp_path: Path) -> None:
    line = "    - onex.cmd.platform.Bad_Name.v1"
    assert _violations(tmp_path, line).strip() == line.strip()
    assert _violations(tmp_path, "    - onex.cmd.platform.no-version") != ""
