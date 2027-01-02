# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every place a round is read says what happened to each change (OMN-28672).

The real orchestrator runs with the stand-ins of
``tests.helpers.pr_sweep_conclusion_world``; one test drives the live reader
class over a stand-in HTTP transport. Expected answers are written by hand.
Repository names and numbers are invented.
"""

from __future__ import annotations

import importlib
import io
import json
import logging
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from omnimarket import github_api
from omnimarket.nodes.node_pr_lifecycle_orchestrator import consumer
from tests.helpers import pr_sweep_conclusion_world as world_module
from tests.helpers.pr_sweep_conclusion_world import (
    MERGED_AT,
    REPO,
    TARGET,
    Change,
    World,
    ledger_merged,
    result_file,
)

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]

# (number, confirmed, reason) for the one round with all six kinds of change.
SIX_KINDS = [
    (1, True, None),
    (2, False, "held"),
    (3, False, "failed"),
    (4, False, "queued"),
    (5, False, "disarmed"),
    (6, False, "failed"),
]


def six_kinds() -> list[Change]:
    return [
        Change(1),
        Change(2, action="held"),
        Change(3, action="failed", error="invented"),
        Change(4, state="OPEN", merged_at=None),
        Change(5, withheld_by_arm_gate=True),
        Change(6, raises=True),
    ]


def rows(conclusions: list[dict[str, Any]]) -> list[tuple[int, bool, str | None]]:
    assert {c["repo"] for c in conclusions} == {REPO}
    return [(c["pr_number"], c["confirmed"], c["reason"]) for c in conclusions]


@pytest.fixture
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "state"
    monkeypatch.setenv("ONEX_STATE_DIR", str(path))
    return path


async def test_the_returned_result_names_every_change_of_the_round(
    state_dir: Path,
) -> None:
    round_ = await World(six_kinds()).run()

    dumped = round_.result.model_dump(mode="json")
    assert rows(dumped["conclusions"]) == SIX_KINDS
    assert dumped["prs_merged"] == 1
    assert [r["pr_number"] for r in dumped["prs_not_confirmed"]] == [2, 3, 4, 5, 6]


async def test_the_result_file_names_every_change_of_the_round(
    state_dir: Path,
) -> None:
    round_ = await World(six_kinds()).run()

    payload = round_.result_file(state_dir)
    assert rows(payload["conclusions"]) == SIX_KINDS


async def test_the_completed_event_names_every_change_of_the_round(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = World(six_kinds())

    class _Uncapped(world_module.RealOrchestrator):
        # The consumer's command carries no wave cap; lift the default so that
        # all six kinds happen in the one round.
        async def handle(self, command: Any) -> Any:
            return await super().handle(
                command.model_copy(update={"merge_wave_cap": 1000})
            )

    monkeypatch.setattr(
        world_module.orchestrator_module,
        "HandlerPrLifecycleOrchestrator",
        lambda event_bus, **_: world.build(_Uncapped, event_bus=event_bus),
    )

    payload = await consumer._invoke_pr_lifecycle(
        consumer._parse_command(
            {
                "correlation_id": str(uuid4()),
                "run_id": "round-six-kinds",
                "merge_only": True,
            }
        )
    )

    assert rows(payload["conclusions"]) == SIX_KINDS


async def test_the_closing_log_line_names_every_change_of_the_round(
    state_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    # A merge-only run returns before the closing line, so this one is not.
    await World(six_kinds()).run(merge_only=False)

    closing = [m for m in caplog.messages if "=== EXIT ===" in m]
    assert len(closing) == 1
    for number, _, reason in SIX_KINDS:
        assert f"{REPO}#{number}={reason or 'merged'}" in closing[0]


async def test_a_stored_result_without_the_conclusions_still_reads(
    state_dir: Path,
) -> None:
    round_ = await World([Change(1)]).run()
    fields = type(round_.result).model_fields
    stored = {
        name: value
        for name, value in round_.result_file(state_dir).items()
        if name in fields and name != "conclusions"
    }

    older = type(round_.result).model_validate(stored)

    assert older.prs_merged == 1
    assert older.conclusions == ()


async def test_a_change_confirmed_by_each_pass_is_counted_from_both(
    state_dir: Path,
) -> None:
    round_ = await World([Change(1)], [Change(2)]).run()

    assert round_.world.pass_index == 2
    assert round_.result.prs_merged == 2
    assert round_.result.prs_not_confirmed == ()
    payload = round_.result_file(state_dir)
    assert payload["prs_merged"] == 2
    assert rows(payload["conclusions"]) == [(1, True, None), (2, True, None)]
    assert ledger_merged(round_.orchestrator, round_.command.run_id) == {
        (REPO, 1),
        (REPO, 2),
    }


async def test_a_later_pass_does_not_take_back_an_earlier_confirmation(
    state_dir: Path,
) -> None:
    round_ = await World([Change(1)], [Change(1, action="held")]).run()

    assert round_.result.prs_merged == 1
    payload = round_.result_file(state_dir)
    assert rows(payload["conclusions"]) == [(1, True, None)]


async def test_an_unconfirmed_change_carries_what_the_last_pass_said(
    state_dir: Path,
) -> None:
    queued = Change(1, state="OPEN", merged_at=None)
    round_ = await World([queued], [Change(1, action="held")]).run()

    assert round_.world.pass_index == 2
    payload = round_.result_file(state_dir)
    assert rows(payload["conclusions"]) == [(1, False, "held")]


class _Token:
    def get_secret_value(self) -> str:
        return "example-value"


class _Credential:
    token = _Token()


async def test_the_live_reader_class_confirms_a_merged_change(
    state_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real reader, its query and its typed answer; only the wire is made up."""
    live_reader_module = importlib.import_module(
        "omnimarket.nodes.node_pr_watcher_closure_reconcile_effect"
        ".handlers.handler_pr_node_states_live"
    )
    change = Change(1)

    def transport(request: Any, timeout: float) -> io.BytesIO:
        ids = json.loads(request.data)["variables"]["ids"]
        node = {
            "id": change.the_node_id,
            "state": "MERGED",
            "mergedAt": MERGED_AT,
            "closedAt": MERGED_AT,
            "number": change.number,
            "baseRefName": TARGET,
            "repository": {"nameWithOwner": REPO},
        }
        assert ids == [change.the_node_id]
        return io.BytesIO(json.dumps({"data": {"nodes": [node]}}).encode("utf-8"))

    monkeypatch.setattr(
        live_reader_module, "github_credential", lambda *_, **__: _Credential()
    )
    monkeypatch.setattr(github_api, "_urlopen", transport)
    world = World([change])
    world.reader = live_reader_module.HandlerPrNodeStatesLive()
    orchestrator = world.build()
    command = world.command()

    result = await orchestrator.handle(command)

    assert result.prs_merged == 1
    assert rows(result_file(state_dir, command.run_id)["conclusions"]) == [
        (1, True, None)
    ]
    assert ledger_merged(orchestrator, command.run_id) == {(REPO, 1)}
