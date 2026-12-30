# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A fill producer's one call per row: site declared, criteria quoted, door asked before the row is written (OMN-27720)."""

from __future__ import annotations

from collections.abc import Collection
from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    ROW_PARK,
    ROW_PARKED,
    ROW_REFUSED,
    ROW_WRITE,
    ProducerRow,
    build_producer_row,
    park_key,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T10:00:00Z"
TREE = frozenset({"src/pkg/app.py", "src/pkg/util.py", "scripts/shrink.py"})
CRITERIA = ("AC1: the door refuses an unsited row", "AC2: a parked row is not rebuilt")
CONTRACT = {"delivers": ["AC1"]}
# The three rows of the 2026-12-16 23:30Z batch fill the door refused with SITE-UNDECLARED, as (name, ticket, pr, text, pr files).
RECORDED: list[tuple[str, str, str, str, list[str] | None]] = [
    (
        "q-auto697-2327",
        "OMN-25055",
        "pkg#697",
        "red CI on src/pkg/app.py",
        ["src/pkg/app.py"],
    ),
    (
        "q-auto698-2327",
        "OMN-25353",
        "pkg#698",
        "the change belongs in src/pkg/util.py",
        ["src/pkg/util.py"],
    ),
    (
        "q-tkt26927-2330",
        "OMN-26927",
        "-",
        "fix src/pkg/app.py, see src/pkg/missing.py",
        None,
    ),
]


def _tree_for(repo: str, base: str) -> Collection[str]:
    assert base == "dev"
    return TREE


def _row(
    ticket: str,
    pr: str,
    text: str,
    files: list[str] | None,
    parked: dict[str, str] | None = None,
    **changed: Any,
) -> ProducerRow:
    kwargs: dict[str, Any] = {
        "ticket_title": "Fix the thing",
        "ticket_text": text,
        "ticket_state": "In Progress",
        "live_criteria": CRITERIA,
        "pr_files": files,
        "pr_title": "AC1 fix",
        "contract": CONTRACT,
        "tree_for": _tree_for,
        "public_repos": frozenset(),
        "parked": parked or {},
        "now": NOW,
    }
    return build_producer_row(ticket, "pkg", pr, "Fix it.", **(kwargs | changed))


@pytest.mark.parametrize(("name", "ticket", "pr", "text", "files"), RECORDED)
def test_fill_line_site_door_recorded_producer_rows_pass(
    name: str, ticket: str, pr: str, text: str, files: list[str] | None
) -> None:
    got = _row(ticket, pr, text, files)
    assert got.status == ROW_WRITE, name
    assert got.refusals == ()
    assert "SITE-UNDECLARED" not in got.brief
    assert got.brief.startswith("fix-site: pkg@dev:src/pkg/")
    assert f"ticket-criteria: {ticket}" in got.brief
    assert "> AC1: the door refuses an unsited row" in got.brief


def test_fill_line_site_declared_row_names_path_present_at_base() -> None:
    got = _row("OMN-26927", "-", RECORDED[2][3], None)
    assert "fix-site: pkg@dev:src/pkg/app.py" in got.brief
    assert "missing.py" not in got.brief.split("\n", 1)[0]


def test_fill_line_site_parked_row_writes_nothing_twice() -> None:
    first = _row("OMN-1", "-", "no usable path here", None)
    assert first.status == ROW_PARK
    assert first.brief == ""
    assert first.reason == "needs-site"
    assert first.park_key == park_key("OMN-1", "-", "Fix it.")
    again = _row(
        "OMN-1",
        "-",
        "no usable path here",
        None,
        {first.park_key or "": "2026-12-17T09:00:00Z"},
    )
    assert again.status == ROW_PARKED
    assert again.brief == ""
    assert again.park_key is None


def test_a_continued_row_with_no_declared_scope_is_refused_and_not_written() -> None:
    got = _row(*RECORDED[0][1:], pr_title="Fix the thing", contract=None)
    assert (got.status, got.brief, got.park_key) == (ROW_REFUSED, "", None)
    assert len(got.refusals) == 1
    assert got.refusals[0].startswith("SCOPE-UNDECLARED pkg#697 ")
    assert "`proves: AC1, AC2`" in got.refusals[0]


@pytest.mark.parametrize(
    ("pr_title", "contract", "line"),
    [
        ("Fix the thing", {"delivers": ["AC2"]}, "proves: AC2"),
        ("AC1 fix", None, "proves: AC1"),
    ],
)
def test_a_continued_row_scope_is_the_contract_or_the_title(
    pr_title: str, contract: dict[str, Any] | None, line: str
) -> None:
    got = _row(*RECORDED[0][1:], pr_title=pr_title, contract=contract)
    assert got.status == ROW_WRITE
    assert [row for row in got.brief.splitlines() if row.startswith("proves:")] == [
        line
    ]
