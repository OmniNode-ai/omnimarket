# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A caller's pin is a preference; explicit brief prerequisites bind placement."""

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
CITED = f"Read {REPORT} first, then fix."
INLINE = "## Problem\nA lane cannot read it.\n## Root cause\nNo file field.\n## Smallest fix\nRefuse the brief.\n"


@pytest.mark.parametrize(
    "brief",
    [
        f"Task: {CITED}",
        "Task: read ~/.claude_scratch/reports/x.md first.",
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


LEDGER = "Task: read each change's line of the integration ledger and fix it."
LEDGER_BLOCK = (
    "Ledger lines:\n2026-12-12T01:00:00Z | STATUS | omnimarket#7849 | merged\n"
)


@pytest.mark.parametrize(
    "brief",
    [
        LEDGER,
        "Task: read the integration-ledger line for each change.",
        "Task: see the ledger line for omnimarket#7849 before you start.",
        "Task: the ledger line for omnimarket 7849 says what landed.",
        f"Required host: host-a\n{LEDGER}",
    ],
)
def test_ledger_reading_without_block_refuses(brief):
    with pytest.raises(ValueError, match="ledger"):
        NodeBriefPrerequisitesCompute().handle(
            ModelBriefPrerequisitesRequest(brief, None)
        )


@pytest.mark.parametrize(
    "brief",
    [
        f"{LEDGER}\n{LEDGER_BLOCK}",
        f"{LEDGER}\n{LEDGER_BLOCK}\nMore work.",
        f"Required host: host-a\nHost-local inputs: host-a:/x/ledger.md\n{LEDGER}",
        f"```text\n{LEDGER}\n```\nWork.",
        f"> {LEDGER}\nWork.",
    ],
)
def test_ledger_reading_with_block_or_host_input_passes(brief):
    NodeBriefPrerequisitesCompute().handle(ModelBriefPrerequisitesRequest(brief, None))


@pytest.mark.parametrize(
    "brief",
    [
        pytest.param(f"{LEDGER}\nLedger lines:\n\nWork.", id="empty"),
        pytest.param(f"{LEDGER}\nLedger lines:\n{'x' * 6001}\n", id="over-cap"),
    ],
)
def test_ledger_lines_block_empty_or_over_cap_refuses(brief):
    with pytest.raises(ValueError, match="Ledger lines"):
        NodeBriefPrerequisitesCompute().handle(
            ModelBriefPrerequisitesRequest(brief, None)
        )


def test_ledger_lines_block_at_the_cap_passes():
    body = "x" * 5999
    NodeBriefPrerequisitesCompute().handle(
        ModelBriefPrerequisitesRequest(f"{LEDGER}\nLedger lines:\n{body}\n", None)
    )


@pytest.mark.parametrize(
    "brief",
    [
        "Task: fix the handler.",
        "Task: append a row to the rolling ledger when done.",
        "Task: write the integration tests.",
    ],
)
def test_brief_naming_no_ledger_passes(brief):
    NodeBriefPrerequisitesCompute().handle(ModelBriefPrerequisitesRequest(brief, None))
