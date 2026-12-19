# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the READING-REPEAT refusal when integration reading units fire too soon."""

from __future__ import annotations

from typing import Any

import pytest

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    row_verdict,
)

pytestmark = pytest.mark.unit

NOW = "2026-12-17T10:00:00Z"
PARTIAL_TIME = "2026-12-17T09:30:00Z"
ROLL_TIME = "2026-12-17T08:00:00Z"
TREE = frozenset({"src/pkg/mod.py"})
CRITERIA = frozenset(
    {"AC1: integration reading refuses repeat -- falsifier: pytest -k repeat"}
)
BRIEF = "kind: analysis\nIntegration reading unit\nrun the analysis"


def _kw(**over: Any) -> dict[str, Any]:
    kw: dict[str, Any] = {
        "live_criteria": CRITERIA,
        "base_tree": lambda _repo, _base: TREE,
        "public_repos": frozenset({"pubrepo"}),
        "parked": {},
        "now": NOW,
        "last_partial_at": None,
        "latest_roll_at": None,
    }
    kw.update(over)
    return kw


def _verdict(
    brief: str = BRIEF, ticket: str = "OMN-1", repo: str = "pkg", **over: Any
) -> tuple[str, ...]:
    return row_verdict(ticket, repo, "-", brief, **_kw(**over))


def _has(result: tuple[str, ...], code: str) -> bool:
    return any(item.startswith(code) for item in result)


def test_reading_repeat_refused() -> None:
    """A partial reading newer than the roll triggers READING-REPEAT."""
    result = _verdict(
        last_partial_at=lambda _ticket: PARTIAL_TIME,
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert _has(result, "READING-REPEAT")
    refusal = next(item for item in result if item.startswith("READING-REPEAT"))
    assert PARTIAL_TIME in refusal
    assert ROLL_TIME in refusal
    assert "next dev image roll" in refusal
    assert "own ticket" in refusal
    assert "widen" not in refusal


def test_reading_repeat_places() -> None:
    """Three placement cases: no partial, partial older than roll, newest is done."""
    # Case 1: no partial reading at all (reader returns None)
    result_no_partial = _verdict(
        last_partial_at=lambda _ticket: None,
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert not _has(result_no_partial, "READING-REPEAT")

    # Case 2: partial older than roll (partial predates the latest roll)
    result_old_partial = _verdict(
        last_partial_at=lambda _ticket: "2026-12-17T07:00:00Z",
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert not _has(result_old_partial, "READING-REPEAT")

    # Case 3: newest reading is done (reader returns None because terminal)
    result_done = _verdict(
        last_partial_at=lambda _ticket: None,
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert not _has(result_done, "READING-REPEAT")


def test_reading_repeat_refusal_names_fix() -> None:
    """The refusal message contains actionable guidance strings."""
    result = _verdict(
        last_partial_at=lambda _ticket: PARTIAL_TIME,
        latest_roll_at=lambda: ROLL_TIME,
    )
    refusal = next(item for item in result if item.startswith("READING-REPEAT"))
    # Must name the fix paths
    assert "next dev image roll" in refusal
    assert "own ticket" in refusal
    # Must not suggest widening
    assert "widen" not in refusal
    # Must contain both timestamps
    assert PARTIAL_TIME in refusal
    assert ROLL_TIME in refusal


def test_reading_repeat_unreadable_refuses_nothing() -> None:
    """When readers raise OSError, return None, or are omitted, no refusal fires."""

    # Case 1: reader raises OSError
    def _boom(_ticket: str) -> str | None:
        raise OSError("cannot read partial")

    result_oserror = _verdict(
        last_partial_at=_boom,
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert not _has(result_oserror, "READING-REPEAT")

    # Case 2: reader returns None (no partial exists)
    result_none = _verdict(
        last_partial_at=lambda _ticket: None,
        latest_roll_at=lambda: ROLL_TIME,
    )
    assert not _has(result_none, "READING-REPEAT")

    # Case 3: both readers omitted (default None)
    kw = _kw()
    kw.pop("last_partial_at")
    kw.pop("latest_roll_at")
    result_omitted = row_verdict("OMN-1", "pkg", "-", BRIEF, **kw)
    assert not _has(result_omitted, "READING-REPEAT")
