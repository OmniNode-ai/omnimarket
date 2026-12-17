# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the whole-line verdict a fill producer asks before it writes a queue line."""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    batch_verdicts,
    park_key,
    row_verdict,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T10:00:00Z"
HOUR_AGO = "2026-12-17T09:00:00Z"
TWO_DAYS_AGO = "2026-12-15T09:00:00Z"
TREE = frozenset({"src/pkg/mod.py", "src/pkg/sub/other.py"})
CRITERIA = frozenset(
    {"AC1: the door refuses an unsited row -- falsifier: pytest -k door"}
)
QUOTE = (
    "ticket-criteria: OMN-1\n"
    "> AC1: the  door refuses an unsited row -- falsifier: pytest -k door"
)
SITE = "fix-site: pkg@dev:src/pkg/mod.py"
LAB_NODE = "node_lab_" + "fill_effect"
LAB_HOST = "h" + "2" + "02"


def _tree(repo: str, base: str) -> frozenset[str]:
    return TREE


def _kw(**over: object) -> dict[str, object]:
    kw: dict[str, object] = {
        "live_criteria": CRITERIA,
        "base_tree": _tree,
        "public_repos": frozenset({"pubrepo"}),
        "parked": {},
        "now": NOW,
    }
    kw.update(over)
    return kw


def _verdict(
    brief: str, ticket: str = "OMN-1", repo: str = "pkg", **over: object
) -> tuple[str, ...]:
    return row_verdict(ticket, repo, "-", brief, **_kw(**over))  # type: ignore[arg-type]


def _has(result: tuple[str, ...], code: str) -> bool:
    return any(item.startswith(code) for item in result)


def test_fill_line_site_door_read_only_row_needs_marker() -> None:
    brief = "Read the lane report and summarise it."
    assert _has(_verdict(brief), "SITE-UNDECLARED")
    assert _verdict("kind: analysis\n" + brief) == ()


def test_fill_line_site_door_code_row_with_site_and_criteria_passes() -> None:
    assert _verdict(f"{SITE}\n{QUOTE}\nfix it") == ()


def test_fill_line_site_declared_path_must_exist_at_base() -> None:
    result = _verdict(f"fix-site: pkg@dev:src/pkg/missing.py\n{QUOTE}")
    assert _has(result, "SITE-UNDECLARED")


def test_fill_line_site_declared_creates_needs_parent_directory() -> None:
    assert _verdict(f"creates: pkg@dev:src/pkg/sub/new.py\n{QUOTE}") == ()
    assert _has(
        _verdict(f"creates: pkg@dev:src/nowhere/new.py\n{QUOTE}"), "SITE-UNDECLARED"
    )


def test_fill_line_site_declared_criteria_must_match_live_text() -> None:
    edited = f"{SITE}\nticket-criteria: OMN-1\n> AC1: edited"
    assert _has(_verdict(edited), "CRITERIA-UNQUOTED")
    assert _has(_verdict(SITE), "CRITERIA-UNQUOTED")
    assert _has(
        _verdict(f"{SITE}\n{QUOTE}", live_criteria=frozenset()), "NEEDS-CRITERIA"
    )


def test_fill_line_site_parked_ticket_row_parks_once_and_edit_unparks() -> None:
    brief = "Fix the thing the ticket describes.\n" + QUOTE
    assert _has(_verdict(brief), "SITE-UNDECLARED")
    key = park_key("OMN-1", "-", brief)
    parked = {key: HOUR_AGO}
    second = _verdict(brief, parked=parked)
    assert len(second) == 1
    assert second[0].startswith("PARKED ")
    assert "SITE-UNDECLARED" in second[0]
    edited = _verdict(brief + "\nmore text", parked=parked)
    assert _has(edited, "SITE-UNDECLARED")
    assert not _has(edited, "PARKED")
    assert _has(_verdict(brief, parked={key: TWO_DAYS_AGO}), "SITE-UNDECLARED")
    assert not _has(_verdict(brief, parked={key: TWO_DAYS_AGO}), "PARKED")
    assert key != park_key("OMN-2", "-", brief)


def test_fill_line_site_parked_key_ignores_line_name() -> None:
    key = park_key("OMN-1", "-", "brief")
    assert len(key) == 40
    kw = _kw(parked={key: HOUR_AGO})
    for name in ("q-a", "q-b"):
        rows = [[name, "OMN-1", "pkg", "-", "-", "brief", "sonnet"]]
        result = batch_verdicts(rows, **kw)  # type: ignore[arg-type]
        assert result[0][1][0].startswith("PARKED ")


def test_fill_line_site_door_public_repo_lab_names() -> None:
    quote = f"AC1: the door refuses an unsited row {LAB_NODE}"
    brief = (
        f"fix-site: pubrepo@dev:src/pkg/{LAB_NODE}/mod.py\n"
        f"ticket-criteria: OMN-1\n> {quote}"
    )
    kw = {
        "repo": "pubrepo",
        "base_tree": lambda _r, _b: frozenset({f"src/pkg/{LAB_NODE}/mod.py"}),
        "live_criteria": frozenset({quote}),
    }
    assert _verdict(brief, **kw) == ()
    assert _has(_verdict(brief + f"\nrun it on {LAB_NODE}", **kw), "PUBLIC-LAB")
    assert _has(_verdict(brief + f"\nrun it on {LAB_HOST}", **kw), "PUBLIC-LAB")
    # a private repo may name them
    assert not _has(_verdict(f"{SITE}\n{QUOTE}\non {LAB_HOST}"), "PUBLIC-LAB")


def test_fill_line_site_door_umbrella_ticket_refused_as_before(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ONEX_UMBRELLA_TICKETS", "OMN-19998")
    result = _verdict(f"{SITE}\n{QUOTE}", ticket="OMN-19998")
    assert any("umbrella ticket OMN-19998" in item for item in result)


def test_fill_line_site_door_every_problem_in_one_call() -> None:
    result = _verdict(f"fix it\nrun on {LAB_HOST}", repo="pubrepo")
    assert _has(result, "SITE-UNDECLARED")
    assert _has(result, "CRITERIA-UNQUOTED")
    assert _has(result, "PUBLIC-LAB")


def test_fill_line_site_door_scratch_path_is_mac_bound() -> None:
    path = "/scratch/work/reports/report.md"
    assert _has(_verdict(f"{SITE}\n{QUOTE}\nsee {path}"), "MAC-BOUND")
    quoted = frozenset({f"AC1: see {path}"})
    brief = f"{SITE}\nticket-criteria: OMN-1\n> AC1: see {path}"
    assert not _has(_verdict(brief, live_criteria=quoted), "MAC-BOUND")


def test_fill_line_site_door_batch_returns_one_pair_per_row() -> None:
    good = f"{SITE}\n{QUOTE}".replace("\n", "\\n")
    rows: list[list[str]] = [
        ["q-1", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["q-2", "OMN-1"],
        ["", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["# comment"],
        ["q-1", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        ["q-3", "OMN-1", "pkg", "-", "-", "no site", "sonnet"],
        ["q-4", "OMN-1", "pkg", "-", "-", good, "sonnet"],
        [],
    ]
    result = batch_verdicts(rows, **_kw())  # type: ignore[arg-type]
    assert len(result) == len(rows) == 8
    names = [name for name, _ in result]
    assert names == ["q-1", "q-2", "", "# comment", "q-1", "q-3", "q-4", ""]
    assert result[0][1] == ()
    assert result[1][1]
    assert result[2][1]
    assert result[3][1]
    assert result[4][1] == ("DUPLICATE q-1",)
    assert _has(result[5][1], "SITE-UNDECLARED")
    assert result[6][1] == ()
    assert result[7][1]
