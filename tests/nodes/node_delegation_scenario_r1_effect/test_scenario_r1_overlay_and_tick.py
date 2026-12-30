# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings overlay and the scheduled tick of scenario R1 (OMN-27762).

The overlay names where each run variable is found (the existing OpenRouter key name, the chosen model) and holds no key. The tick
runs the scenario once as a SCHEDULE run and records its conclusion; a missing ledger route refuses with 65.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path

import pytest

from omnimarket.handlers.delegation_readiness_scenario import ScenarioTickBuild
from omnimarket.handlers.delegation_scenario_runtime import InMemoryScenarioEventSink
from omnimarket.handlers.delegation_scenario_settings import load_settings_overlay
from omnimarket.models.model_delegation_scenario import EnumScenarioTrigger
from omnimarket.nodes.node_delegation_scenario_r1_effect import (
    scenario_r1_tick_cli as tick,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.handlers.handler_scenario_r1 import (
    HandlerScenarioR1,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.scenario_r1_loading import (
    NODE_DIR,
)
from tests.nodes.node_delegation_scenario_r1_effect.test_golden_chain_scenario_r1_effect import (
    KEY,
    RUNTIME,
    ScriptedOnex,
    make_handler,
)

pytestmark = pytest.mark.unit


def test_the_overlay_finds_the_key_by_its_existing_name_and_holds_no_key() -> None:
    overlay = load_settings_overlay(NODE_DIR / str(RUNTIME.settings_overlay_relpath))
    by_env = {setting.env: setting for setting in overlay.settings}
    assert set(by_env) == {RUNTIME.key_env, RUNTIME.model_env}
    assert by_env[RUNTIME.key_env].secret == "OPENROUTER_API_KEY"
    assert by_env[RUNTIME.model_env].secret == "ONEX_OPENROUTER_DEFAULT_MODEL"
    assert not by_env[RUNTIME.model_env].value
    text = (NODE_DIR / str(RUNTIME.settings_overlay_relpath)).read_text(
        encoding="utf-8"
    )
    assert "sk-" not in text


def _factory(rows: list[str], onex: ScriptedOnex) -> ScenarioTickBuild:
    def build(
        environment: Mapping[str, str], trigger: EnumScenarioTrigger
    ) -> HandlerScenarioR1:
        return make_handler(
            Path(environment[RUNTIME.home_env]),
            runner=onex,
            appender=rows.append,
            sink=InMemoryScenarioEventSink(),
            trigger=trigger,
        )

    return build


def test_the_tick_runs_a_schedule_run_and_records_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rows: list[str] = []
    state = tmp_path / "state"
    code = tick.main(
        ["--omni-home", str(tmp_path / "registry"), "--state-dir", str(state)],
        build=_factory(rows, ScriptedOnex()),
    )
    assert code == 0
    assert "trigger=schedule" in rows[0]
    record = json.loads((state / "last-run.json").read_text(encoding="utf-8"))
    assert record["scenario"] == "R1"
    assert record["conclusion"] == "success"
    assert KEY not in capsys.readouterr().out


def test_the_tick_exits_one_on_a_red_run(tmp_path: Path) -> None:
    rows: list[str] = []
    state = tmp_path / "state"
    code = tick.main(
        ["--omni-home", str(tmp_path / "registry"), "--state-dir", str(state)],
        build=_factory(rows, ScriptedOnex("wrong_model")),
    )
    assert code == 1
    assert (
        json.loads((state / "last-run.json").read_text(encoding="utf-8"))["conclusion"]
        == "failure"
    )


def test_the_tick_with_no_ledger_route_refuses_with_65(tmp_path: Path) -> None:
    state = tmp_path / "state"

    def refuse(
        environment: Mapping[str, str], trigger: EnumScenarioTrigger
    ) -> HandlerScenarioR1:
        raise RuntimeError("no ledger route")

    code = tick.main(
        ["--omni-home", str(tmp_path / "registry"), "--state-dir", str(state)],
        build=refuse,
    )
    assert code == 65
    assert (
        json.loads((state / "last-run.json").read_text(encoding="utf-8"))["conclusion"]
        == "refused"
    )


def test_the_overlay_reads_the_provider_key_folder() -> None:
    overlay = load_settings_overlay(NODE_DIR / str(RUNTIME.settings_overlay_relpath))
    assert overlay.folder == "/lab-provider-keys"


def test_no_model_literal_in_the_overlay_or_the_node_source() -> None:
    """The model is resolved from the declared setting by name; no model-id literal is in the node's files."""
    # The shape of a provider model id: a vendor slug, a slash, a name that carries a version number or a size.
    model_id = re.compile(
        r"\b[a-z][a-z0-9-]*/[a-z0-9._:-]*(?:\d\.\d|-\d+b\b)[a-z0-9._:-]*", re.IGNORECASE
    )
    assert model_id.search("vendor/some-model-3.1-8b"), (
        "positive control: the shape matches a model id"
    )
    offenders = [
        str(path.relative_to(NODE_DIR))
        for path in sorted(NODE_DIR.rglob("*"))
        if path.is_file()
        and path.suffix in {".py", ".yaml"}
        and model_id.search(path.read_text(encoding="utf-8"))
    ]
    assert offenders == []
    overlay = load_settings_overlay(NODE_DIR / str(RUNTIME.settings_overlay_relpath))
    by_env = {setting.env: setting for setting in overlay.settings}
    assert by_env[RUNTIME.model_env].secret == "ONEX_OPENROUTER_DEFAULT_MODEL"
    assert by_env[RUNTIME.model_env].value is None
