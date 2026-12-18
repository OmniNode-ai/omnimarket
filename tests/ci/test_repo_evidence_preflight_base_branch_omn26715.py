# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""The legacy-keyed preflights wait only on pull requests based on dev or main.

The repo-evidence verifier runs only for dev and main bases, so a pull request
based on an integration branch never gets a dod-verify check and the preflight
polled its whole window, then failed. The two consumers now exit at once for any
other base; dev and main keep waiting and still fail closed.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]
CONSUMERS = ("auto-merge.yml", "dep-health-gate.yml")


def _run(filename: str, base_ref: str) -> subprocess.CompletedProcess[str]:
    workflow = yaml.safe_load((ROOT / ".github/workflows" / filename).read_text())
    step = workflow["jobs"]["occ-preflight"]["steps"][0]
    assert step["env"]["BASE_REF"] == "${{ github.event.pull_request.base.ref }}"
    script = step["run"].replace("${{ github.event_name }}", "pull_request")
    stub = (
        'sleep() { return 0; }\ngh() { echo "gh must not be called" >&2; return 1; }\n'
    )
    return subprocess.run(
        ["bash", "-e", "-c", stub + script.replace("deadline=2580", "deadline=10")],
        env={
            **os.environ,
            "BASE_REF": base_ref,
            "REPO": "OmniNode-ai/omnimarket",
            "HEAD_SHA": "a" * 40,
            "GITHUB_EVENT_NAME": "pull_request",
        },
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("filename", CONSUMERS)
def test_integration_base_skips_the_wait(filename: str) -> None:
    result = _run(filename, "integration/launch-20261126")
    output = result.stdout + result.stderr
    assert result.returncode == 0, output
    assert "gh must not be called" not in output
    assert "not dev or main" in output


@pytest.mark.parametrize("filename", CONSUMERS)
@pytest.mark.parametrize("base_ref", ["dev", "main"])
def test_dev_and_main_still_wait_and_fail_closed(filename: str, base_ref: str) -> None:
    result = _run(filename, base_ref)
    output = result.stdout + result.stderr
    assert "not dev or main" not in output
    assert result.returncode == 1, output
