# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the site a fill producer declares on a queue line, and the one read-only rule the door shares."""

from __future__ import annotations

from collections.abc import Callable, Collection

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    PARK_REASON_NEEDS_SITE,
    SiteDecision,
    declare_or_park,
    declare_row_site,
    is_read_only,
    park_key,
    row_verdict,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T10:00:00Z"
HOUR_AGO = "2026-12-17T09:00:00Z"
TWO_DAYS_AGO = "2026-12-15T09:00:00Z"
TREE = frozenset({"src/pkg/app.py", "src/pkg/util.py", "scripts/shrink.py"})
BASELINE = frozenset({"scripts/shrink.py"})
CRITERIA = frozenset({"AC1: the door refuses an unsited row"})
QUOTE = "ticket-criteria: OMN-1\n> AC1: the door refuses an unsited row"


def _tree_for(repo: str, base: str) -> Collection[str]:
    assert base == "dev"
    return TREE


def _decide(
    text: str,
    pr_files: list[str | tuple[str, str]] | None,
    *,
    title: str = "Fix the thing",
    tree_for: Callable[[str, str], Collection[str]] = _tree_for,
) -> SiteDecision:
    return declare_row_site(title, text, pr_files, "pkg", tree_for, baseline=BASELINE)


def _door(brief: str) -> tuple[str, ...]:
    return row_verdict(
        "OMN-1",
        "pkg",
        "-",
        brief,
        live_criteria=CRITERIA,
        base_tree=_tree_for,
        public_repos=frozenset(),
        parked={},
        now=NOW,
    )


def test_fill_line_site_declared_from_pr_skips_baselined_and_removed_files() -> None:
    files: list[str | tuple[str, str]] = [
        "scripts/shrink.py",
        ("src/pkg/gone.py", "removed"),
        "src/pkg/new.py",
        "src/pkg/util.py",
    ]
    got = _decide("red CI on the pull request", files)
    assert got.kind == "site"
    assert got.line == "fix-site: pkg@dev:src/pkg/util.py"


def test_fill_line_site_declared_from_pr_prefers_file_the_ticket_names() -> None:
    files: list[str | tuple[str, str]] = ["src/pkg/app.py", "src/pkg/util.py"]
    got = _decide("the change belongs in `src/pkg/util.py`", files)
    assert got.line == "fix-site: pkg@dev:src/pkg/util.py"


def test_fill_line_site_declared_from_pr_baselined_file_allowed_when_named() -> None:
    got = _decide("edit scripts/shrink.py", ["scripts/shrink.py", "src/pkg/app.py"])
    assert got.line == "fix-site: pkg@dev:scripts/shrink.py"


def test_fill_line_site_declared_from_pr_ticket_row_first_named_path_at_base() -> None:
    got = _decide(
        "see src/pkg/missing.py then src/pkg/app.py and src/pkg/util.py", None
    )
    assert got.kind == "site"
    assert got.line == "fix-site: pkg@dev:src/pkg/app.py"


def test_fill_line_site_declared_from_pr_line_passes_the_door() -> None:
    got = _decide("fix src/pkg/app.py", None)
    assert _door(f"{got.line}\n{QUOTE}\nproves: AC1\nfix it") == ()


def test_fill_line_site_declared_from_pr_read_only_ticket_is_analysis() -> None:
    got = _decide("a read-only reading of src/pkg/app.py please", None)
    assert got.kind == "analysis"
    assert got.line == "kind: analysis"
    assert _door(f"{got.line}\nread it") == ()


def test_fill_line_site_parked_needs_site_returns_park_decision() -> None:
    cases: list[list[str | tuple[str, str]] | None] = [
        None,
        ["scripts/shrink.py"],
        [("src/pkg/app.py", "removed")],
    ]
    for files in cases:
        got = _decide("no usable path here", files)
        assert got.kind == "park"
        assert got.reason == PARK_REASON_NEEDS_SITE == "needs-site"
        assert got.line == ""


def test_fill_line_site_parked_needs_site_second_fill_writes_nothing() -> None:
    brief = "Fix the thing the ticket describes."
    decision = _decide("no usable path here", None)
    line, key = declare_or_park("OMN-1", "-", brief, decision, parked={}, now=NOW)
    assert line is None
    assert key == park_key("OMN-1", "-", brief)
    again = declare_or_park(
        "OMN-1", "-", brief, decision, parked={key: HOUR_AGO}, now=NOW
    )
    assert again == (None, None)
    later = declare_or_park(
        "OMN-1", "-", brief, decision, parked={key: TWO_DAYS_AGO}, now=NOW
    )
    assert later == (None, key)


def test_fill_line_site_parked_needs_site_site_decision_writes_its_line() -> None:
    decision = _decide("fix src/pkg/app.py", None)
    got = declare_or_park("OMN-1", "-", "brief", decision, parked={}, now=NOW)
    assert got == ("fix-site: pkg@dev:src/pkg/app.py", None)


@pytest.mark.parametrize(
    ("line", "read_only"),
    [
        ("kind: analysis", True),
        ("lane kind: analysis", True),
        ("- kind: analysis", True),
        ("* kind: analysis", True),
        ("kind: analysis (read-only)", True),
        ("Kind: Analysis", True),
        ("kind:analysis", False),
        ("see kind: analysis", False),
    ],
)
def test_fill_line_site_door_read_only_spellings(line: str, read_only: bool) -> None:
    brief = f"Read the report.\n{line}\nthen summarise it."
    assert is_read_only(brief) is read_only
    refusals = _door(f"{brief}\n{QUOTE}")
    assert any(r.startswith("SITE-UNDECLARED") for r in refusals) is not read_only
