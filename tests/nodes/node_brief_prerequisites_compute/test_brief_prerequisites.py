# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A caller's pin is a preference; explicit brief prerequisites bind placement."""

import pytest

from omnimarket.nodes.node_brief_prerequisites_compute import (
    NodeBriefPrerequisitesCompute,
)
from omnimarket.nodes.node_brief_prerequisites_compute.models.model_brief_prerequisites import (
    ModelBriefPrerequisitesRequest,
)

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("brief", "pin", "host", "required", "inputs"),
    [
        ("Work.", None, None, False, ()),
        ("Work.", "host-a", "host-a", False, ()),
        ("Required host: host-a", None, "host-a", True, ()),
        ("Host-local inputs: host-a:/tmp/input", None, "host-a", True, ("/tmp/input",)),
        ("Host-local inputs: ~/input", "host-a", "host-a", True, ("~/input",)),
        ("```text\nRequired host: host-b\n```\nWork.", "host-a", "host-a", False, ()),
        ("> Required host: host-b\nWork.", "host-a", "host-a", False, ()),
        (" Required host: host-b\nWork.", "host-a", "host-a", False, ()),
    ],
)
def test_prerequisite_metadata(brief, pin, host, required, inputs):
    result = NodeBriefPrerequisitesCompute().handle(
        ModelBriefPrerequisitesRequest(brief, pin)
    )
    assert (result.host, result.required, result.inputs) == (host, required, inputs)


@pytest.mark.parametrize(
    ("brief", "pin", "error"),
    [
        ("Required host: host-a", "host-b", "conflicting host"),
        ("Host-local inputs: /tmp/input", None, "require a host"),
        ("Required host: host-a\nHost-local inputs: relative", None, "rooted paths"),
        ("Host-local inputs:", "host-a", "at least one path"),
        ("Required host: host-a host-b", None, "one pool host"),
    ],
)
def test_invalid_prerequisites_refuse(brief, pin, error):
    with pytest.raises(ValueError, match=error):
        NodeBriefPrerequisitesCompute().handle(
            ModelBriefPrerequisitesRequest(brief, pin)
        )


_U = "/" + "Users"  # a launching-host home root, built so no machine path is spelled
_BAD_TASK = (
    "# Brief: q-example\n\n## 2. Task\n\n"
    "Fix it. Read .claude_scratch/reports/five-whys-2026-12-05.md first "
    f"({_U}/someone/work/.claude_scratch/reports/five-whys-2026-12-05.md).\n\n"
    "## 3. Rules\n\nWrite to `$OMNI_HOME/.claude_scratch/reports/<lane>.md`.\n"
)
_INLINE = (
    "\n## Cited report\n\n### Problem\nLanes cannot read the report.\n\n"
    "### Root cause\nThe queue line has no file field.\n\n"
    "### Smallest fix\nRefuse the brief at the gate.\n"
)


def _handle(brief, pin=None):
    return NodeBriefPrerequisitesCompute().handle(
        ModelBriefPrerequisitesRequest(brief, pin)
    )


def test_cited_local_report_path_is_refused():
    with pytest.raises(ValueError, match="cites a local path"):
        _handle(_BAD_TASK)


def test_cited_users_path_alone_is_refused():
    with pytest.raises(ValueError, match="cites a local path"):
        _handle(f"## 2. Task\n\nSee {_U}/someone/notes.md for the plan.\n")


def test_cited_path_with_inline_sections_passes():
    assert _handle(_BAD_TASK + _INLINE).host is None


def test_cited_path_with_oversize_inline_sections_is_refused():
    big = _INLINE.replace("Refuse the brief at the gate.", "x" * 6001)
    with pytest.raises(ValueError, match="6000"):
        _handle(_BAD_TASK + big)


def test_cited_path_with_host_local_inputs_passes():
    brief = _BAD_TASK + "\nHost-local inputs: lab:/data/reports/five-whys.md\n"
    result = _handle(brief)
    assert (result.host, result.required) == ("lab", True)


def test_path_in_rules_section_or_fence_is_not_task_text():
    brief = (
        f"## 2. Task\n\nFix it.\n```\n{_U}/x/y.md\n```\n\n"
        f"## 3. Rules\n\nSee {_U}/x/y.md and .claude_scratch/reports/z.md\n"
    )
    assert _handle(brief).host is None
