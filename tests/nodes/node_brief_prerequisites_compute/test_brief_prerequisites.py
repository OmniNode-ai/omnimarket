# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A caller's pin is a preference; explicit brief prerequisites bind placement."""

import os
import re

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


REPORT = ".claude_scratch/reports/5w-retarch.md"
HOST_LOCAL_ABS_REPORT = os.sep.join(
    ["", "Users", "someone", ".claude_scratch", "reports", "x.md"]
)
CITED = f"Read {REPORT} first, then fix."
INLINE = "## Problem\nA lane cannot read it.\n## Root cause\nNo file field.\n## Smallest fix\nRefuse the brief.\n"


@pytest.mark.parametrize(
    "brief",
    [
        f"Task: {CITED}",
        f"Task: read {HOST_LOCAL_ABS_REPORT} first.",
        f"Required host: host-a\nTask: {CITED}",
        f"Task: {CITED}\n## Problem\nonly one section\n",
        pytest.param(f"Task: {CITED}\n{INLINE}" + "x" * 6000, id="over-cap"),
    ],
)
def test_cited_local_report_without_inline_sections_refuses(brief):
    with pytest.raises(ValueError, match="cites a local report"):
        NodeBriefPrerequisitesCompute().handle(
            ModelBriefPrerequisitesRequest(brief, None)
        )


@pytest.mark.parametrize(
    "brief",
    [
        f"Task: {CITED}\n{INLINE}",
        f"Required host: host-a\nHost-local inputs: host-a:/x/{REPORT}\nTask: {CITED}",
        "Task: a report under the reports directory, no path named.",
        f"```text\n{CITED}\n```\nWork.",
        "Task: write to $OMNI_HOME/.claude_scratch/reports/<lane>-<stamp>.md",
    ],
)
def test_cited_local_report_with_content_or_host_passes(brief):
    NodeBriefPrerequisitesCompute().handle(ModelBriefPrerequisitesRequest(brief, None))


def test_refusal_names_the_launching_host_report_path():
    with pytest.raises(ValueError, match=re.escape(REPORT)):
        NodeBriefPrerequisitesCompute().handle(
            ModelBriefPrerequisitesRequest(f"Task: {CITED}", None)
        )


def test_inline_sections_turn_a_refused_report_path_into_a_pass():
    """The same cited path is refused bare and passes once its sections are carried inline."""
    node = NodeBriefPrerequisitesCompute()
    with pytest.raises(ValueError, match=re.escape(REPORT)):
        node.handle(ModelBriefPrerequisitesRequest(f"Task: {CITED}", None))
    node.handle(ModelBriefPrerequisitesRequest(f"Task: {CITED}\n{INLINE}", None))
