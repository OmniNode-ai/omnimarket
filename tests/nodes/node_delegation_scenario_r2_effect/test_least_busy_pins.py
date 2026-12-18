# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two pinned local servers are added least busy first when the pool is empty (OMN-23172).

Recorded failure: the lab's spread group was empty, so the run fell back to the pinned settings in declared order. The
first pinned server was busy; the run's pinned delegation did not finish inside the 240 s command timeout and read exit
124 with no accepted attempt, so ``delegated_to_local_url`` failed. The second pinned server was idle. With a ``load``
reading, the run adds the two least busy servers first (unreadable after readable, ties keep declared order).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import pytest

from omnimarket.handlers.delegation_scenario_runtime import InMemoryScenarioEventSink
from omnimarket.models.model_delegation_scenario import (
    EnumScenarioConclusion,
    ModelScenarioR2RunCommand,
)
from omnimarket.nodes.node_delegation_scenario_r2_effect.handlers.handler_scenario_r2 import (
    HandlerScenarioR2,
    ModelCommandOutcome,
)
from tests.nodes.node_delegation_scenario_r2_effect.test_golden_chain_scenario_r2_effect import (
    NOW,
    RUNTIME,
    SETTINGS,
    ScriptedOnex,
)
from tests.nodes.node_delegation_scenario_r2_effect.test_local_pool_chain import (
    RefusingOnex,
)

pytestmark = pytest.mark.unit

FIRST = "http://lab-a.invalid:8000"
SECOND = "http://lab-b.invalid:8000"
SERVED = "served-model-x"
PINS = {
    **SETTINGS,
    RUNTIME.local_first_env: f"{FIRST}|{SERVED}",
    RUNTIME.local_second_env: f"{SECOND}|{SERVED}",
}


class BusyFirstOnex(RefusingOnex):
    """A ``delegate`` pinned to the first server added, when that server is the busy one, does not finish: exit 124."""

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: str | None,
        home: Path,
        timeout_seconds: int,
    ) -> ModelCommandOutcome:
        args = list(argv)[1:]
        if args[:1] == ["delegate"] and self.added_urls and self.added_urls[0] == FIRST:
            return ModelCommandOutcome(returncode=124, stderr="command timeout")
        return super().run(
            argv, stdin=stdin, home=home, timeout_seconds=timeout_seconds
        )


def _lister(served: dict[str, str]) -> Callable[[str], Sequence[str] | None]:
    return lambda origin: (served[origin],) if origin in served else None


def _run(
    tmp_path: Path,
    onex: ScriptedOnex,
    *,
    served: dict[str, str] | None,
    load: Callable[[Sequence[str]], Mapping[str, int | None]] | None = None,
) -> tuple[EnumScenarioConclusion, tuple[str, ...], str]:
    handler = HandlerScenarioR2(
        RUNTIME,
        home=tmp_path,
        environment=PINS,
        runner=onex,
        appender=[].append,
        sink=InMemoryScenarioEventSink(),
        clock=lambda: NOW,
        pool=None,
        lister=None if served is None else _lister(served),
        load=load,
    )
    result = handler.handle(ModelScenarioR2RunCommand())
    return result.conclusion, result.assertions, result.detail


def test_failing_control_busy_first_pin_with_no_load_reading_times_out(
    tmp_path: Path,
) -> None:
    onex = BusyFirstOnex(live=[FIRST, SECOND])
    conclusion, assertions, detail = _run(
        tmp_path, onex, served={FIRST: SERVED, SECOND: SERVED}, load=None
    )
    assert conclusion is EnumScenarioConclusion.FAILURE
    assert "-delegated_to_local_url" in assertions
    assert "exit 124" in detail


def test_busy_first_pin_is_added_second_when_the_load_is_read(
    tmp_path: Path,
) -> None:
    onex = BusyFirstOnex(live=[FIRST, SECOND])
    conclusion, _, detail = _run(
        tmp_path,
        onex,
        served={FIRST: SERVED, SECOND: SERVED},
        load=lambda _origins: {FIRST: 7, SECOND: 0},
    )
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.added_urls == [SECOND, FIRST]


def test_unreadable_load_sorts_after_a_readable_one(tmp_path: Path) -> None:
    onex = BusyFirstOnex(live=[FIRST, SECOND])
    conclusion, _, detail = _run(
        tmp_path,
        onex,
        served={FIRST: SERVED, SECOND: SERVED},
        load=lambda _origins: {FIRST: None, SECOND: 3},
    )
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.added_urls == [SECOND, FIRST]


def test_equal_load_keeps_the_declared_order(tmp_path: Path) -> None:
    onex = RefusingOnex(live=[FIRST, SECOND])
    conclusion, _, detail = _run(
        tmp_path,
        onex,
        served={FIRST: SERVED, SECOND: SERVED},
        load=lambda _origins: {FIRST: 0, SECOND: 0},
    )
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.added_urls == [FIRST, SECOND]


def test_read_waiting_names_the_count_of_each_origin_and_none_for_an_unread_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from omnimarket.models.delegation.model_endpoint_load import ModelEndpointLoad
    from omnimarket.models.delegation.model_endpoint_load_snapshot import (
        ModelEndpointLoadSnapshot,
    )
    from omnimarket.nodes.node_delegation_scenario_r2_effect import lab_local_pool

    def fake_read(targets: Mapping[str, str]) -> ModelEndpointLoadSnapshot:
        return ModelEndpointLoadSnapshot(
            as_of=datetime(2026, 12, 16, tzinfo=UTC),
            loads=(
                ModelEndpointLoad(backend_ref=FIRST, waiting=4),
                ModelEndpointLoad(backend_ref=SECOND, reason="timed out"),
            ),
        )

    monkeypatch.setattr(lab_local_pool, "_read_load", fake_read)
    assert lab_local_pool.read_waiting([FIRST, SECOND]) == {FIRST: 4, SECOND: None}
