# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A pinned local server is added with the model id it lists now, not the id the pin names (OMN-23172).

Recorded failure: the lab's two PCs moved to another model while the pins still named ``Qwen3.8-27B``. With no spread
pool to read (the routing declarations name one spread member), the run added each pinned server with the old id, and
the add's own test delegation was refused (``model_attribution_mismatch``); since OMN-26620 a refused add saves nothing,
so ``local_added`` and every later local assertion read red. The pin is a hint: the server's own model list names the id.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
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
    ModelLocalServer,
)
from tests.nodes.node_delegation_scenario_r2_effect.test_golden_chain_scenario_r2_effect import (
    NOW,
    RUNTIME,
    SETTINGS,
    ScriptedOnex,
)
from tests.nodes.node_delegation_scenario_r2_effect.test_local_pool_chain import (
    FixedPool,
    RefusingOnex,
)

pytestmark = pytest.mark.unit

FIRST = "http://lab-a.invalid:8000"
SECOND = "http://lab-b.invalid:8000"
OLD = "Qwen3.8-27B"
SERVED = "Qwen4-35B-A3B"
PINS = {
    **SETTINGS,
    RUNTIME.local_first_env: f"{FIRST}|{OLD}",
    RUNTIME.local_second_env: f"{SECOND}|{OLD}",
}


class ModelPinnedOnex(RefusingOnex):
    """The product's add test: a model the server does not serve is refused and saves nothing (OMN-26620 AC52)."""

    def __init__(self, served: dict[str, str]) -> None:
        super().__init__(live=list(served))
        self.served = served

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: str | None,
        home: Path,
        timeout_seconds: int,
    ) -> ModelCommandOutcome:
        args = list(argv)[1:]
        if args[:3] == ["models", "add", "local"]:
            url = args[args.index("--url") + 1]
            model = args[args.index("--model") + 1]
            if url in self.served and self.served[url] != model:
                return ModelCommandOutcome(
                    returncode=1, stderr="model_attribution_mismatch"
                )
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
    pool: FixedPool | None = None,
) -> tuple[EnumScenarioConclusion, tuple[str, ...], str]:
    handler = HandlerScenarioR2(
        RUNTIME,
        home=tmp_path,
        environment=PINS,
        runner=onex,
        appender=[].append,
        sink=InMemoryScenarioEventSink(),
        clock=lambda: NOW,
        pool=pool,
        lister=None if served is None else _lister(served),
    )
    result = handler.handle(ModelScenarioR2RunCommand())
    return result.conclusion, result.assertions, result.detail


def test_failing_control_pins_that_name_a_model_the_servers_left_read_red(
    tmp_path: Path,
) -> None:
    onex = ModelPinnedOnex({FIRST: SERVED, SECOND: SERVED})
    conclusion, assertions, _ = _run(tmp_path, onex, served=None)
    assert conclusion is EnumScenarioConclusion.FAILURE
    assert "-local_added" in assertions
    assert onex.local == []


def test_pinned_servers_are_added_with_the_ids_they_list(tmp_path: Path) -> None:
    onex = ModelPinnedOnex({FIRST: SERVED, SECOND: SERVED})
    conclusion, _, detail = _run(tmp_path, onex, served={FIRST: SERVED, SECOND: SERVED})
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.added_urls == [FIRST, SECOND]
    assert onex.local == [SERVED, SERVED]


def test_a_pinned_id_the_server_still_lists_is_kept(tmp_path: Path) -> None:
    onex = ModelPinnedOnex({FIRST: OLD, SECOND: OLD})
    conclusion, _, detail = _run(tmp_path, onex, served={FIRST: OLD, SECOND: OLD})
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.local == [OLD, OLD]


def test_a_server_that_lists_nothing_keeps_its_pin_and_the_add_reports_it(
    tmp_path: Path,
) -> None:
    onex = ModelPinnedOnex({FIRST: SERVED, SECOND: SERVED})
    conclusion, assertions, _ = _run(tmp_path, onex, served={})
    assert conclusion is EnumScenarioConclusion.FAILURE
    assert "-local_added" in assertions


def test_the_one_server_pool_spare_is_added_with_its_listed_id(tmp_path: Path) -> None:
    live = ModelLocalServer(base_url=FIRST, model_id=SERVED)
    onex = ModelPinnedOnex({FIRST: SERVED, SECOND: SERVED})
    conclusion, _, detail = _run(
        tmp_path,
        onex,
        served={FIRST: SERVED, SECOND: SERVED},
        pool=FixedPool([live]),
    )
    assert conclusion is EnumScenarioConclusion.SUCCESS, detail
    assert onex.local == [SERVED, SERVED]
