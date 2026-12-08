# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Tests (Split) job puts the ``onex`` launcher in the repo venv (OMN-19998).

omnibase-core 0.47.85 on declares no ``onex`` launcher; the customer package
``omninode-onex`` does. ``uv sync --locked`` installs only the repo's own
lock, so after the core pin moves past 0.47.85 ``.venv/bin/onex`` is absent and
every test that runs the real launcher fails with FileNotFoundError or skips.
The job must install the package with ``--no-deps`` (the same form the
customer clean-install job uses) between the sync and the first pytest step.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CI_YML = REPO_ROOT / ".github" / "workflows" / "ci.yml"


JOB_NAME_PREFIXES = ("Tests (Split", "Integration Silent-Skip Guard")


def _tests_job_steps(prefix: str = JOB_NAME_PREFIXES[0]) -> list[dict[str, Any]]:
    workflow = yaml.safe_load(CI_YML.read_text(encoding="utf-8"))
    jobs: dict[str, dict[str, Any]] = workflow["jobs"]
    matches = [
        job for job in jobs.values() if str(job.get("name", "")).startswith(prefix)
    ]
    assert len(matches) == 1, f"expected exactly one {prefix!r} job"
    return list(matches[0]["steps"])


def _index(steps: list[dict[str, Any]], needle: str) -> int:
    for i, step in enumerate(steps):
        if needle in str(step.get("run", "")):
            return i
    raise AssertionError(f"no step runs {needle!r}")


@pytest.mark.parametrize("prefix", JOB_NAME_PREFIXES)
def test_tests_job_installs_the_customer_package_without_its_pins(prefix: str) -> None:
    steps = _tests_job_steps(prefix)
    sync = _index(steps, "uv sync --locked")
    install = _index(steps, "packages/omninode-onex")
    pytest_step = _index(steps, "uv run pytest")
    assert "--no-deps" in steps[install]["run"], (
        "the customer package pins other core/infra versions; --no-deps keeps the lock"
    )
    assert sync < install < pytest_step


def test_control_a_job_without_the_install_step_is_detected() -> None:
    steps = [
        s
        for s in _tests_job_steps()
        if "packages/omninode-onex" not in str(s.get("run", ""))
    ]
    try:
        _index(steps, "packages/omninode-onex")
    except AssertionError:
        return
    raise AssertionError(
        "control failed: a step list without the install still matched"
    )
