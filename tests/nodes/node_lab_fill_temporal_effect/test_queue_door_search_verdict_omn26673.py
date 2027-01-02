# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The queue door asks a code line that creates a file for its search verdict, and takes no loose script (OMN-26673).

The known case is a recorded order for one new disk cleaner that named a site and carried no search verdict.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_queue_brief_lines import (
    HandlerQueueBriefLines,
    is_loose_script,
    search_line_fault,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    LaneQueueError,
    parse_line,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_brief_lines import (
    ModelQueueBriefLinesRequest,
)

pytestmark = pytest.mark.unit

ORDER = (
    "ONE cleaner that acts by how full the drive is, built by extending node_temp_retention_effect: "
    "owner known by the job name or run id, an ended job loses its folders wherever they lie."
)
NEW_CLEANER = (
    "creates: omnimarket@dev:src/omnimarket/nodes/node_temp_retention_effect/"
    "handlers/handler_disk_cleaner.py"
)
SEARCH = (
    "Search: node_host_disk_orchestrator, node_host_disk_decision_compute, "
    "node_temp_retention_effect; verdict EXTEND"
)
CRITERION = "AC1: isolated: the cleaner frees space -- falsifier: uv run pytest tests/nodes/x.py -q"


def _brief(*lines: str) -> str:
    return "\n".join(
        (
            ORDER,
            "kind: code",
            "ticket-criteria: OMN-1",
            f"> {CRITERION}",
            "proves: AC1",
            *lines,
        )
    )


def _queue_line(brief: str) -> str:
    cells = ("q-cleaner", "OMN-1", "omnimarket", "any", "-", brief, "sonnet")
    return "\t".join(cell.replace("\n", "\\n") for cell in cells)


def _refusal(*lines: str) -> str:
    try:
        parse_line(_queue_line(_brief(*lines)), umbrella_tickets=("OMN-99999",))
    except LaneQueueError as exc:
        return str(exc)
    return ""


def test_the_recorded_cleaner_order_is_refused_without_a_search_verdict() -> None:
    assert "SEARCH-UNDECLARED" in _refusal(NEW_CLEANER)


def test_the_same_line_with_its_search_verdict_is_taken() -> None:
    assert _refusal(NEW_CLEANER, SEARCH) == ""


@pytest.mark.parametrize("verdict", ["REUSE", "COMPOSE", "EXTEND", "NEW"])
def test_each_verdict_is_taken(verdict: str) -> None:
    assert _refusal(NEW_CLEANER, f"Search: node_temp_retention_effect; {verdict}") == ""


@pytest.mark.parametrize(
    ("lines", "why"),
    [
        ((), "no `Search:` line"),
        ((SEARCH, SEARCH), "2 `Search:` lines"),
        (("Search:",), "names no verdict"),
        (("Search: node_temp_retention_effect",), "names no verdict"),
        (("Search: node_temp_retention_effect; new",), "names no verdict"),
        (("Search: NEW",), "names no part"),
        (("Search: verdict NEW",), "names no part"),
        (("Search: tbd NEW",), "names no part"),
        (("Search: REUSEABLE parts",), "names no verdict"),
        ((f"> {SEARCH}",), "no `Search:` line"),
        (("```", SEARCH, "```"), "no `Search:` line"),
    ],
)
def test_a_search_line_that_says_too_little_is_refused(
    lines: tuple[str, ...], why: str
) -> None:
    said = _refusal(NEW_CLEANER, *lines)
    assert "SEARCH-UNDECLARED" in said
    assert why in said


def test_a_listed_search_line_and_a_found_nothing_line_are_taken() -> None:
    assert _refusal(NEW_CLEANER, f"- {SEARCH}") == ""
    assert _refusal(NEW_CLEANER, "Search: none found; NEW") == ""


def test_a_line_that_only_edits_needs_no_search_line() -> None:
    site = "fix-site: omnimarket@dev:src/omnimarket/nodes/node_temp_retention_effect"
    assert _refusal(site) == ""


def test_a_quoted_or_fenced_site_line_creates_nothing() -> None:
    assert _refusal(f"> {NEW_CLEANER}") == ""
    assert _refusal("```", NEW_CLEANER, "```") == ""


@pytest.mark.parametrize(
    "site",
    [
        "creates: omnimarket@dev:scripts/disk_cleaner.sh",
        "fix-site: omnimarket@dev:scripts/disk_cleaner.py",
        "fix-site: omnimarket@dev:disk_cleaner.py",
        "fix-site: omnimarket@dev:bin/disk-cleaner",
    ],
)
def test_a_loose_script_site_is_refused_with_or_without_a_search_line(
    site: str,
) -> None:
    assert "LOOSE-SCRIPT" in _refusal(site)
    assert "LOOSE-SCRIPT" in _refusal(site, SEARCH)


def test_a_loose_script_is_refused_beside_a_node_site() -> None:
    said = _refusal(NEW_CLEANER, SEARCH, "fix-site: omnimarket@dev:scripts/x.sh")
    assert "LOOSE-SCRIPT" in said
    assert "scripts/x.sh" in said
    assert "SEARCH-UNDECLARED" not in said


def test_a_read_only_line_is_not_asked() -> None:
    result = HandlerQueueBriefLines().handle(
        ModelQueueBriefLinesRequest(
            brief=f"{NEW_CLEANER}\nfix-site: a@dev:scripts/x.sh",
            own=f"{NEW_CLEANER}\nfix-site: a@dev:scripts/x.sh",
            pr="-",
            read_only=True,
        )
    )
    assert result.refusals == ()


@pytest.mark.parametrize(
    ("path", "loose"),
    [
        ("scripts/clean.py", True),
        ("scripts/ci/clean.sh", True),
        ("scripts/ci", True),
        ("scripts/onex", True),
        ("bin/clean.bash", True),
        ("tools/clean.zsh", True),
        ("clean.sh", True),
        ("Makefile", False),
        ("pyproject.toml", False),
        ("conftest.py", False),
        ("scripts/table.yaml", False),
        ("src/pkg/nodes/node_x/handlers/handler_x.py", False),
        ("tests/scripts/test_clean.py", False),
        ("plugins/omni/skills/a/scripts/run.py", False),
    ],
)
def test_what_counts_as_a_loose_script(path: str, loose: bool) -> None:
    assert is_loose_script(path) is loose


def test_search_line_fault_is_empty_for_one_good_line() -> None:
    assert search_line_fault(["node_a, node_b; REUSE"]) == ""
