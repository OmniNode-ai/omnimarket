# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ancestry read the standup milestone node asks of Linear through this node (OMN-26999)."""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.nodes.node_linear_snapshot_effect import runtime_linear_snapshot
from omnimarket.nodes.node_linear_snapshot_effect.ticket_ancestry import (
    ancestry_query,
    read_ancestry,
)

pytestmark = pytest.mark.unit


def nested(*chain: str) -> dict[str, Any] | None:
    node: dict[str, Any] | None = None
    for identifier in reversed(chain):
        node = {"identifier": identifier, "parent": node}
    return node


def test_only_ticket_ids_are_put_into_the_query() -> None:
    query = ancestry_query(["OMN-10", 'OMN-1") { x } #', "OMN-11"])
    assert 'a0: issue(id: "OMN-10")' in query
    assert 'a1: issue(id: "OMN-11")' in query
    assert "x }" not in query
    assert "parent" in query


def test_each_ticket_maps_to_its_chain_and_an_unknown_one_to_nothing() -> None:
    seen: list[str] = []

    def post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        seen.append(query)
        return {"a0": nested("OMN-10", "OMN-5", "OMN-1"), "a1": None}

    assert read_ancestry(["OMN-10", "OMN-404", "nonsense"], post) == {
        "OMN-10": ["OMN-10", "OMN-5", "OMN-1"],
        "OMN-404": [],
    }
    assert len(seen) == 1


def test_no_ticket_asks_nothing() -> None:
    def post(query: str, variables: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("no read is made")

    assert read_ancestry(["nonsense"], post) == {}


def test_the_command_line_prints_the_chains_as_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        runtime_linear_snapshot,
        "read_ancestry",
        lambda tickets: {t: [t, "OMN-1"] for t in tickets},
    )
    assert runtime_linear_snapshot.main(["--ancestry", "OMN-10,OMN-11"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "OMN-10": ["OMN-10", "OMN-1"],
        "OMN-11": ["OMN-11", "OMN-1"],
    }


def test_a_failed_read_exits_one_with_the_reason(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(tickets: list[str]) -> dict[str, list[str]]:
        raise RuntimeError("LINEAR_API_KEY is not set")

    monkeypatch.setattr(runtime_linear_snapshot, "read_ancestry", broken)
    assert runtime_linear_snapshot.main(["--ancestry", "OMN-10"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    assert "LINEAR_API_KEY is not set" in captured.err


def test_a_snapshot_still_needs_its_out_dir() -> None:
    with pytest.raises(SystemExit) as stop:
        runtime_linear_snapshot.main([])
    assert stop.value.code == 2
