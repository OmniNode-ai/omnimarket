# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Parity table: the closed list of `delegated=0` reasons applies to governed TERMINAL rows."""

from __future__ import annotations

import pytest

from omnimarket.handlers import ledger_row_grammar as g

pytestmark = pytest.mark.unit

TS = "2026-10-01T03:00:00Z"


def _row(reason: str, actor: str = "claude:sonnet:remote-lane", extra: str = "") -> str:
    return (
        f"{TS} | TERMINAL | lane=lane-a | actor={actor} | friction=none"
        f" | delegated=0 delegation_reason={reason}{extra}"
    )


@pytest.mark.parametrize(
    "reason",
    [
        "route-unavailable:none",
        "route-unavailable:one-line",
        "not-attempted:time-box",
        "not-attempted:the",
    ],
)
def test_refused_reasons_on_remote_lane(reason: str) -> None:
    result = g.delegation_cell_reason(_row(reason))
    assert result is not None
    assert "OMN-27494" in result


@pytest.mark.parametrize(
    "reason",
    [
        "route-unavailable:3f2b8c1e-1a2b-4c3d-8e4f-5a6b7c8d9e0f",
        "route-refused:SOME_CODE",
        "not-attempted:done",
        "no-text-or-code",
        "read-only-lane",
    ],
)
def test_accepted_reasons_on_remote_lane(reason: str) -> None:
    assert g.delegation_cell_reason(_row(reason)) is None


def test_lane_authored_with_pr_cell() -> None:
    row = _row("lane-authored:x", extra=" | pr=omnimarket#1")
    assert g.delegation_cell_reason(row) is None


@pytest.mark.parametrize(
    "reason",
    [
        "route-unavailable:none",
        "route-unavailable:one-line",
        "not-attempted:time-box",
        "not-attempted:the",
    ],
)
def test_refused_reasons_accepted_on_script_actor(reason: str) -> None:
    row = _row(reason, actor="script:landing-controller")
    assert g.delegation_cell_reason(row) is None


@pytest.mark.parametrize(
    "tail",
    [
        "delegation_reason=no text step",
        "delegation_reason=delegation-step-failed",
        "(no text-shaped step)",
        "delegation_reason=no-text-or-code and some prose",
    ],
)
def test_open_forms_are_refused(tail: str) -> None:
    row = (
        f"{TS} | TERMINAL | lane=lane-a | actor=claude:sonnet:remote-lane"
        f" | friction=none | delegated=0 {tail}"
    )
    result = g.delegation_cell_reason(row)
    assert result is not None
    assert "OMN-27494" in result
