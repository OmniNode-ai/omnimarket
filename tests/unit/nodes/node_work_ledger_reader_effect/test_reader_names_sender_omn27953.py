# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A reader run names itself as the sender of every ledger-query request it makes (OMN-27953).

The reader is the one process every ledger read goes through, and each run is named (``--reader
ledger-msg-inbox``). The name is declared as ``ONEX_LEDGER_SENDER`` for the run, so the shared
client stamps it on each request whether the route is the bus session (in this process) or the
command route (a child process that inherits the environment), and the member's counting line tells
one reader from another. A sender a unit already declared is kept, and a lane that runs the reader
is named after the reader, so the lane that asks every minute is read too.
"""

from __future__ import annotations

import os

import pytest

from omnimarket.nodes.node_work_ledger_reader_effect.models import (
    ModelPointAnswer,
    ModelPointQuery,
)
from omnimarket.nodes.node_work_ledger_reader_effect.runtime_work_ledger_reader import (
    main,
    reader_sender,
)
from tests.unit.nodes.node_work_ledger_reader_effect.test_reader_rows_window import (
    EXAMPLE,
)

pytestmark = pytest.mark.unit


class _NoAnswer:
    def read(self, query: ModelPointQuery) -> ModelPointAnswer:
        return ModelPointAnswer(error="not-asked-in-this-test")


def test_the_sender_is_the_reader_and_the_lane_that_runs_it() -> None:
    assert (
        reader_sender("ledger-msg-inbox", "lane-a") == "reader:ledger-msg-inbox@lane-a"
    )


def test_a_run_with_no_lane_is_named_by_the_reader_alone() -> None:
    assert reader_sender("landing-metrics", None) == "reader:landing-metrics"
    assert reader_sender("landing-metrics", "  ") == "reader:landing-metrics"


@pytest.fixture
def run_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("ONEX_LEDGER_SENDER", "ONEX_LANE"):
        monkeypatch.setenv(name, "x")
        monkeypatch.delenv(name)
    monkeypatch.setenv("ONEX_LEDGER_READER_OVERLAY", str(EXAMPLE))
    return monkeypatch


def _run() -> None:
    main(
        ["--reader", "ledger-msg-inbox", "--query", "holds"],
        point_read=_NoAnswer(),
    )


def test_a_reader_run_declares_its_name_for_the_client(
    run_env: pytest.MonkeyPatch,
) -> None:
    run_env.setenv("ONEX_LANE", "lane-a")
    _run()
    assert os.environ["ONEX_LEDGER_SENDER"] == "reader:ledger-msg-inbox@lane-a"


def test_a_sender_a_unit_declared_is_kept(run_env: pytest.MonkeyPatch) -> None:
    run_env.setenv("ONEX_LEDGER_SENDER", "ai.omninode.some-tick")
    _run()
    assert os.environ["ONEX_LEDGER_SENDER"] == "ai.omninode.some-tick"
