# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every ledger row the silent-failure alarm appends passes the row grammar (OMN-24052 AC9).

The append refuses a FRICTION row with no ``ticket=``, ``tickets=`` or ``existing=`` cell, so a
class no open ticket owns (tick-liveness among them) was never written and every run exited
non-zero. Each case drives a real tick or decision and judges its rows with the grammar itself.
"""

from __future__ import annotations

import re
from datetime import timedelta
from pathlib import Path

import pytest

from omnimarket.handlers.ledger_row_grammar import row_refusals
from omnimarket.models.silent_failure_alarm import ModelDrainerObservation
from omnimarket.nodes.node_silent_failure_alarm_compute.handlers import (
    handler_tick_liveness_alarm as liveness,
)
from omnimarket.nodes.node_silent_failure_alarm_compute.models import (
    ModelTickLivenessRequest,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models import (
    ModelSilentFailureAlarmOptions,
    ModelSilentFailureAlarmRequest,
)
from tests.helpers.fake_alarm_ledger import LEDGER_FIXTURE_NAME
from tests.nodes.node_silent_failure_alarm_compute.test_golden_chain_silent_failure_alarm_compute import (
    HOST_NOW,
    Watch,
    world,
)
from tests.nodes.node_silent_failure_alarm_effect.test_alarm_one_sender_one_episode import (
    BOUND,
    _launchctl,
    _watcher,
)

pytestmark = pytest.mark.unit

_TICKET_CELL = re.compile(r"\| (?:ticket|tickets|existing)=OMN-\d+(?= \||$)")
STEP = timedelta(minutes=10)


def _check(rows: list[str]) -> None:
    assert rows, "the tick appended no row to judge"
    for row in rows:
        assert _TICKET_CELL.search(row), f"no ticket cell: {row}"
        assert row_refusals(row) == [], (row_refusals(row), row)


def _alarm_rows(options: ModelSilentFailureAlarmOptions) -> list[str]:
    ledger = options.registry_root / LEDGER_FIXTURE_NAME
    return [
        line
        for line in ledger.read_text(encoding="utf-8").splitlines()
        if "lane=silent-failure-alarm" in line
    ]


def _tick(options: ModelSilentFailureAlarmOptions, step: int, merges: int) -> None:
    at = HOST_NOW + step * STEP
    _watcher(options, at, merges)
    watches = {
        host: Watch(
            ModelDrainerObservation(job_state="not-running", status_readable=False)
        )
        for host in options.host_aliases
    }
    HandlerSilentFailureAlarm(options, host_watches=watches).handle(
        ModelSilentFailureAlarmRequest(now=at)
    )


def test_the_tick_liveness_row_passes_the_grammar() -> None:
    result = liveness.HandlerTickLivenessAlarm().handle(
        ModelTickLivenessRequest(
            now=HOST_NOW,
            trend_at=HOST_NOW - timedelta(minutes=339),
            controller_live=True,
        )
    )
    assert result.alarm
    _check([f"{HOST_NOW:%Y-%m-%dT%H:%M:%SZ} | {result.friction_cells}"])


def test_alarm_and_resolved_rows_of_a_real_tick_pass_the_grammar(
    tmp_path: Path,
) -> None:
    options = world(tmp_path).model_copy(update={"min_merges_per_hour": BOUND})
    _tick(options, 0, merges=1)
    for step in (1, 2, 3):
        _tick(options, step, merges=9)
    rows = _alarm_rows(options)
    assert any("class=throughput-results" in row for row in rows), rows
    assert any("resolved=throughput-results" in row for row in rows), rows
    _check(rows)


def test_unowned_job_exit_rows_pass_the_grammar(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    options = world(tmp_path).model_copy(
        update={
            "launchctl": str(_launchctl(tmp_path, "ai.omninode.lab-alarm-broker-lag")),
            "brief_dir": tmp_path / "briefs",
            "dispatch_command": ("true",),
        }
    )
    monkeypatch.setattr(
        HandlerSilentFailureAlarm,
        "_dispatch_job",
        lambda _self, _episode: (False, "refused for the test"),
    )
    HandlerSilentFailureAlarm(options).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=True)
    )
    rows = _alarm_rows(options)
    assert any("class=job-exit" in row for row in rows), rows
    assert any("dispatched=no" in row for row in rows), rows
    _check(rows)


def test_the_dispatch_unconfigured_row_passes_the_grammar(tmp_path: Path) -> None:
    options = world(tmp_path).model_copy(
        update={
            "launchctl": str(_launchctl(tmp_path, "ai.omninode.lab-alarm-broker-lag")),
            "brief_dir": tmp_path / "briefs",
            "dispatch_command": None,
        }
    )
    HandlerSilentFailureAlarm(options).handle(
        ModelSilentFailureAlarmRequest(now=HOST_NOW, apply=True)
    )
    rows = [r for r in _alarm_rows(options) if "class=dispatch-unconfigured" in r]
    _check(rows)
