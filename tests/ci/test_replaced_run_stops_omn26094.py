# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A newer push stops the test groups of the run it replaces (OMN-26094 AC5).

GitHub re-reads a job's condition when its run is cancelled and lets the job run on while the
condition holds; ``always()`` always holds. In run 51882120331 the groups ran on for more than
twenty minutes after the newer push, and the newer run waited for them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

pytestmark = pytest.mark.unit

CI = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "ci.yml"


def _test_job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load(CI.read_text(encoding="utf-8"))["jobs"]["test"]
    return job


def test_the_test_groups_end_with_a_cancelled_run() -> None:
    condition = str(_test_job()["if"])
    assert "always()" not in condition
    assert condition.lstrip().startswith("!cancelled() && ")


def test_the_groups_still_start_after_a_skipped_ancestor() -> None:
    """Without a status function GitHub adds success(), and a skipped ancestor skips the job."""
    job = _test_job()
    condition = str(job["if"])
    assert "cancelled()" in condition
    for needed in ("repo-evidence-preflight", "detect-changes"):
        assert needed in job["needs"]
        assert f"needs.{needed}.result == 'success'" in condition
