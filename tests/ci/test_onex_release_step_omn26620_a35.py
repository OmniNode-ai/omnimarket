# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The release run gives people nothing before each check has passed (OMN-26620 AC238).

Failure mode: the step that puts a release on GitHub runs although an earlier step has failed,
because it has a condition of its own or an error in it is passed over.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

WORKFLOW = (
    Path(__file__).resolve().parents[2] / ".github/workflows/release-omninode-onex.yml"
)


def test_ac238_people_get_a_release_only_after_every_check() -> None:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    steps = workflow["jobs"]["release"]["steps"]
    (publish,) = (
        n for n, step in enumerate(steps) if "uv publish" in str(step.get("run"))
    )
    (page,) = (
        n for n, step in enumerate(steps) if "gh-release" in step.get("uses", "")
    )
    assert page > publish
    for step in steps[publish + 1 :]:
        if "upload-artifact" in step.get("uses", ""):
            continue  # what the install check wrote, kept also when it failed
        assert "if" not in step, step["name"]
        assert "continue-on-error" not in step, step["name"]
        assert "||" not in step.get("run", ""), step["name"]
