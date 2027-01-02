# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27723: the hourly refresh sends one verdict command per open-PR row and writes its cells."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_active_work_owner_refresh_effect.handlers.handler_active_work_owner_refresh import (
    HandlerActiveWorkOwnerRefresh,
)
from omnimarket.nodes.node_active_work_owner_refresh_effect.models.model_active_work_owner_refresh import (
    ModelActiveWorkOwnerRefreshRequest,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.handlers.handler_landing_pr_owner_verdict import (
    HandlerLandingPrOwnerVerdict,
)
from omnimarket.nodes.node_landing_pr_owner_verdict_compute.models.model_landing_pr_owner_verdict import (
    ModelLandingPrOwnerVerdictRequest,
)

_ROOT = Path(__file__).resolve().parents[1]
_NODES = _ROOT / "src" / "omnimarket" / "nodes"
# Tick 16995, one recorded ticks.jsonl line.
_TICK_LINE = (
    (
        Path(__file__).parent
        / "nodes"
        / "node_landing_pr_owner_verdict_compute"
        / "fixtures"
        / "tick_16995_line.jsonl"
    )
    .read_text()
    .strip()
)
_NOW = "2026-12-16T23:46:08Z"

_TRACKER = """# Active work

| id | goal | tickets | PR | owner | state | next step | checked | keys |
|---|---|---|---|---|---|---|---|---|
| A1 | running lease | OMN-1 | repo-b#2425 | no live owner | STALLED 22:00Z: no lane | wait | 22:00Z | k1 |
| A2 | head cap | OMN-2 | omnimarket#7868 | - | STALLED | wait | 22:00Z | k2 |
| A3 | merged | OMN-3 | omnimarket#1 merged | - | DONE | none | 22:00Z | k3 |
| A4 | no pr | OMN-4 | none | - | STALLED | start | 22:00Z | k4 |
| A5 | two prs | OMN-5 | repo-b#2487, omnimarket#7828 | - | STALLED | wait | 22:00Z | k5 |

Trailing prose.
"""
_OPEN = frozenset({"repo-b#2425", "omnimarket#7868", "repo-b#2487", "omnimarket#7828"})


class _Dispatch:
    """Records each command and answers it with the real verdict handler."""

    def __init__(self, answer: bool = True) -> None:
        self.commands: list[dict[str, object]] = []
        self._answer = answer

    def request_verdict(self, payload: dict[str, object]) -> dict[str, object] | None:
        self.commands.append(payload)
        if not self._answer:
            return None
        request = ModelLandingPrOwnerVerdictRequest.model_validate(payload)
        return HandlerLandingPrOwnerVerdict().handle(request).model_dump(mode="json")


def _run(dispatch: _Dispatch, **over: object) -> object:
    fields: dict[str, object] = {
        "tracker_text": _TRACKER,
        "tick_line": _TICK_LINE,
        "now": _NOW,
        "open_prs": _OPEN,
    }
    fields.update(over)
    return HandlerActiveWorkOwnerRefresh(dispatch=dispatch).handle(
        ModelActiveWorkOwnerRefreshRequest.model_validate(fields)
    )


def _rows(text: str) -> dict[str, list[str]]:
    return {
        cells[0]: cells
        for line in text.splitlines()
        if line.startswith("| A")
        for cells in [[c.strip() for c in line.strip("|").split("|")]]
    }


def test_refresh_producer_sends_one_command_per_open_pr_row() -> None:
    dispatch = _Dispatch()
    result = _run(dispatch)
    assert [c["prs"] for c in dispatch.commands] == [
        ["repo-b#2425"],
        ["omnimarket#7868"],
        ["repo-b#2487", "omnimarket#7828"],
    ]
    assert result.status == "written"
    assert result.written_rows == ["A1", "A2", "A5"]


def test_refresh_producer_writes_owner_and_action_cells() -> None:
    result = _run(_Dispatch())
    rows = _rows(result.tracker_text)
    assert (rows["A1"][4], rows["A1"][6]) == ("controller", "worker_running")
    assert (rows["A2"][4], rows["A2"][6]) == ("no live owner", "needs a push")
    assert rows["A5"][4] == "controller"
    assert rows["A5"][6] == "repo-b#2487: worker_running; omnimarket#7828: pending_ci"
    # Rows without an open pull request and the prose are left as they were.
    for line in _TRACKER.splitlines():
        if line.startswith(("| A3", "| A4", "Trailing", "# ")):
            assert line in result.tracker_text.splitlines()


def test_refresh_rows_worker_running_no_longer_stalled_or_ownerless() -> None:
    rows = _rows(_run(_Dispatch()).tracker_text)
    for row in (rows["A1"], rows["A5"]):
        joined = " | ".join(row)
        assert "no live owner" not in joined
        assert "STALLED" not in joined
    assert rows["A1"][5] == "IN-FLIGHT 22:00Z: no lane"
    # A held PR with no owner stays STALLED.
    assert rows["A2"][5] == "STALLED"


def test_refresh_producer_leaves_rows_on_a_stale_tick() -> None:
    result = _run(_Dispatch(), now="2026-12-17T01:00:00Z")
    assert result.status == "refused"
    assert result.tracker_text == _TRACKER
    assert result.written_rows == []
    assert any("seconds old" in r for r in result.refusals)


def test_refresh_producer_leaves_rows_when_no_answer_comes() -> None:
    result = _run(_Dispatch(answer=False))
    assert result.status == "refused"
    assert result.tracker_text == _TRACKER


def test_refresh_producer_declares_its_bus_rights() -> None:
    node = _NODES / "node_active_work_owner_refresh_effect" / "contract.yaml"
    verdict = _NODES / "node_landing_pr_owner_verdict_compute" / "contract.yaml"
    contract = yaml.safe_load(node.read_text())
    target = yaml.safe_load(verdict.read_text())
    command = target["runtime_dispatch"]["command_topic"]
    terminal = target["terminal_event"]
    # The topics are the verdict node's; this client declares none of its own.
    assert contract["event_bus"] == {"subscribe_topics": [], "publish_topics": []}
    grants = {
        (g["resource_type"], g["name"], g["operation"])
        for entry in contract["broker_acl_grants"]
        for g in entry["grants"]
    }
    assert ("TOPIC", command, "WRITE") in grants
    assert ("TOPIC", terminal, "READ") in grants


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__]))
