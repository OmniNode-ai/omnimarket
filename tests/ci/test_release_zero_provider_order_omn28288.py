# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The omninode-onex release grades the built wheel for outside calls before the only upload (OMN-28288)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

_WORKFLOW = Path(__file__).parents[2] / ".github/workflows/release-omninode-onex.yml"
_GATE_MODULE = "runtime_release_zero_provider"
_UPLOAD_MARKERS = ("uv publish", "twine upload", "gh-action-pypi-publish")


def _job() -> dict[str, Any]:
    jobs = yaml.safe_load(_WORKFLOW.read_text())["jobs"]
    assert list(jobs) == ["release"]
    return jobs["release"]


def _text(step: dict[str, Any]) -> str:
    return f"{step.get('run', '')}\n{step.get('uses', '')}"


def _problems(job: dict[str, Any]) -> list[str]:
    steps = job["steps"]
    gates = [i for i, s in enumerate(steps) if _GATE_MODULE in _text(s)]
    uploads = [
        i for i, s in enumerate(steps) if any(m in _text(s) for m in _UPLOAD_MARKERS)
    ]
    if len(gates) != 1 or len(uploads) != 1:
        return [f"expected one gate and one upload step, found {gates} and {uploads}"]
    gate, upload = steps[gates[0]], steps[uploads[0]]
    problems = []
    if gates[0] >= uploads[0]:
        problems.append("the gate runs after the upload")
    if "continue-on-error" in gate or "continue-on-error" in job:
        problems.append("continue-on-error")
    if "if" in gate or "if" in upload:
        problems.append("a condition can skip the gate or upload past its failure")
    if "|| true" in gate["run"] or "set +e" in gate["run"].split(_GATE_MODULE)[1]:
        problems.append("the gate's exit code is swallowed")
    for needed in ("ubuntu:24.04", "dist", "onex delegate", "strace"):
        if needed not in gate["run"]:
            problems.append(f"the gate step does not name {needed}")
    return problems


def test_the_gate_runs_before_the_only_upload() -> None:
    assert _problems(_job()) == []


@pytest.mark.parametrize("fault", ["absent", "after", "continue", "always"])
def test_the_order_check_fails_on_each_fault(fault: str) -> None:
    job = _job()
    steps = job["steps"]
    gate = next(i for i, s in enumerate(steps) if _GATE_MODULE in _text(s))
    if fault == "absent":
        del steps[gate]
    elif fault == "after":
        steps.append(steps.pop(gate))
    elif fault == "continue":
        steps[gate]["continue-on-error"] = True
    else:
        next(s for s in steps if "uv publish" in _text(s))["if"] = "always()"
    assert _problems(job)
