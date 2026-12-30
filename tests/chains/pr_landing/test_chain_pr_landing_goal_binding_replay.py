# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Landing histories with and without a goal binding replay (OMN-28612).

The chain runs through the dispatch callback the runtime builds for the
orchestrator and a private PostgreSQL server; each phase is its own process.
``goal_binding_history_before.json`` holds the messages, rows and commands the
version before the binding wrote. ``goal_binding_proof`` runs that version
itself beside this one; this file needs no second source tree.

The repository, numbers and heads are invented. A missing PostgreSQL server
tool fails the tests as not judged.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import omnimarket
from tests.chains.pr_landing.goal_binding_cases import (
    Cluster,
    case_before,
    case_bound,
    cluster,
    mentions_binding,
    record,
)
from tests.chains.pr_landing.goal_binding_verdict import binding_differences

pytestmark = pytest.mark.integration

_HEAD = Path(omnimarket.__file__).resolve().parents[1]
_BEFORE = Path(__file__).with_name("goal_binding_history_before.json")


@pytest.fixture(scope="module")
def server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Cluster]:
    with cluster(tmp_path_factory.mktemp("goal-binding-pg")) as started:
        yield started


def _before() -> dict[str, Any]:
    recorded: dict[str, Any] = json.loads(_BEFORE.read_text(encoding="utf-8"))
    return recorded


def test_goal_binding_replay_of_a_stored_history_from_before_is_unbound(
    server: Cluster,
) -> None:
    before = _before()

    assert not mentions_binding(before)
    assert case_before(_HEAD, server, before, same_rows=False) == []


def test_goal_binding_replay_with_the_setting_on_keeps_one_binding(
    server: Cluster,
) -> None:
    assert case_bound(_HEAD, server) == []


@pytest.mark.parametrize("setting", ["unset", "off"])
def test_goal_binding_replay_with_the_setting_never_on_writes_no_field(
    server: Cluster, setting: str
) -> None:
    history = record(_HEAD, server, setting)
    steps = [*history["written"], *history["restarted"]]

    assert [step["refused"] for step in steps if step["refused"]] == []
    assert history["row_refusals"] == []
    assert history["written"][-1]["lost_clearing"]
    assert not mentions_binding(steps)


_BOUND = {
    "generation": 3,
    "judgment_id": "3f2c1b0a-9d8e-4c7b-a6f5-e4d3c2b1a090",
    "repository": "OmniNode-ai/omnimarket",
    "pr_number": 4242,
    "head_sha": "1" * 40,
}


@pytest.mark.parametrize(
    ("command", "flight", "bound", "expected"),
    [
        ({"goal_binding": _BOUND}, {"goal_binding": _BOUND}, True, []),
        (
            {"goal_binding": _BOUND},
            {"goal_binding": {**_BOUND, "generation": 4}},
            True,
            ["differs: generation"],
        ),
        ({}, {"goal_binding": _BOUND}, True, ["missing in command"]),
        (
            {"goal_binding": None},
            {},
            False,
            ["field present while unbound: command"],
        ),
    ],
)
def test_goal_binding_replay_verdict_names_each_difference(
    command: dict[str, Any],
    flight: dict[str, Any],
    bound: bool,
    expected: list[str],
) -> None:
    assert binding_differences(command, flight, bound) == expected
