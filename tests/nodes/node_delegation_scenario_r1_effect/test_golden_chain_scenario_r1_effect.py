# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden and error chain of scenario R1 (OMN-27762): one run writes one STATUS row and emits one result on the bus.

The golden chain runs the scenario against a scripted ``onex`` that behaves as the product does for a customer with one
provider key. The error chains are the named injected breaks: each makes exactly one product behaviour wrong and shows the
scenario red for that reason, while the same scripted product without the break is green.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.delegation_scenario_runtime import (
    InMemoryScenarioEventSink,
    ProtocolScenarioEventSink,
    render_systemd,
)
from omnimarket.models.model_delegation_scenario import (
    EnumScenarioConclusion,
    EnumScenarioTrigger,
    ModelScenarioR1RunCommand,
    from_status_row,
)
from omnimarket.models.model_scenario_command_outcome import ModelCommandOutcome
from omnimarket.nodes.node_delegation_scenario_r1_effect.handlers.handler_scenario_r1 import (
    HandlerScenarioR1,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.models.model_scenario_r1_wiring import (
    ModelScenarioR1Wiring,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.scenario_r1_cli import (
    WiringContainer,
    build_runner,
)
from omnimarket.nodes.node_delegation_scenario_r1_effect.scenario_r1_loading import (
    load_runtime,
    load_schedule,
)
from omnimarket.protocols.protocol_scenario_command_runner import (
    ProtocolScenarioCommandRunner,
)

pytestmark = pytest.mark.unit

TERMINAL = "onex.evt.omnimarket.delegation-scenario-result.v1"
NOW = datetime(2026, 12, 17, 9, 6, 30, tzinfo=UTC)
RUNTIME = load_runtime()
KEY = "the-customer-key-value-0001"
MODEL = "vendor/chosen-model"
SETTINGS = {RUNTIME.key_env: KEY, RUNTIME.model_env: MODEL}
PROVIDER = RUNTIME.provider
BACKEND = f"cloud-{PROVIDER}-chat"


class ScriptedOnex:
    """A stand-in for the onex command with the product's behaviour, and one named wrong behaviour when asked."""

    def __init__(self, brk: str | None = None, *, throttled_runs: int = 0) -> None:
        self.brk = brk
        self.throttled_runs = throttled_runs
        self.registered = False
        self.calls: list[list[str]] = []
        self.stdin: list[str | None] = []

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: str | None,
        home: Path,
        timeout_seconds: int,
    ) -> ModelCommandOutcome:
        args = list(argv)[1:]
        self.calls.append(args)
        self.stdin.append(stdin)
        assert home.is_dir()
        if args[:2] == ["models", "list"]:
            row = {
                "provider": PROVIDER,
                "set_up": self.registered,
                "models": [MODEL] if self.registered else [],
            }
            return ModelCommandOutcome(returncode=0, stdout=json.dumps(row))
        if args[:2] == ["models", "add"]:
            if self.brk == "onboarding_fails":
                return ModelCommandOutcome(returncode=1, stderr="key refused")
            self.registered = True
            echo = f"registered {KEY}" if self.brk == "key_echoed" else "{}"
            return ModelCommandOutcome(returncode=0, stdout=echo)
        if args[0] == "delegate":
            return self._delegate()
        return ModelCommandOutcome(returncode=2, stderr="unknown command")

    def _delegate(self) -> ModelCommandOutcome:
        if not self.registered and self.brk != "keyless_accepted":
            return ModelCommandOutcome(
                returncode=1,
                stdout=json.dumps(
                    {"error_code": "ONEX_CORE_041_INVALID_CONFIGURATION"}
                ),
            )
        if self.throttled_runs > 0 and self.registered:
            self.throttled_runs -= 1
            attempt: dict[str, object] = {
                "backend_id": BACKEND,
                "model_id": MODEL,
                "acceptance_decision": "reject",
                "failure_class": "rate_limited",
            }
            return ModelCommandOutcome(returncode=1, stdout=self._receipt([attempt]))
        backend = "cloud-other-chat" if self.brk == "leaves_provider" else BACKEND
        model = "vendor/other-model" if self.brk == "wrong_model" else MODEL
        attempt = {
            "backend_id": backend,
            "model_id": model,
            "host": "example.invalid"
            if self.brk == "wrong_host"
            else RUNTIME.provider_host,
            "acceptance_decision": "accept",
        }
        return ModelCommandOutcome(
            returncode=0, stdout="transport line\n" + self._receipt([attempt])
        )

    def _receipt(self, attempts: list[dict[str, object]]) -> str:
        payload: dict[str, object] = {"attempts": attempts}
        if self.brk == "omninode_contact":
            payload["callback"] = "https://api.omninode.ai/receipts"
        return json.dumps({"result": {"terminal_payload": {"payload": payload}}})


def make_handler(
    home: Path,
    *,
    runner: ProtocolScenarioCommandRunner,
    appender: Callable[[str], None],
    sink: ProtocolScenarioEventSink,
    environment: Mapping[str, str] | None = None,
    trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
    sleeper: Callable[[float], None] = lambda _seconds: None,
) -> HandlerScenarioR1:
    wiring = ModelScenarioR1Wiring(
        runtime=RUNTIME,
        home=home,
        environment=SETTINGS if environment is None else environment,
        runner=runner,
        appender=appender,
        sink=sink,
        terminal_topic=TERMINAL,
        trigger=trigger,
        clock=lambda: NOW,
        sleeper=sleeper,
    )
    return HandlerScenarioR1(WiringContainer(wiring))  # type: ignore[arg-type]


def _run(
    tmp_path: Path,
    onex: ScriptedOnex,
    *,
    settings: dict[str, str] | None = None,
    trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
    slept: list[float] | None = None,
) -> tuple[HandlerScenarioR1, list[str], InMemoryScenarioEventSink]:
    rows: list[str] = []
    sink = InMemoryScenarioEventSink()
    pauses = slept if slept is not None else []
    handler = make_handler(
        tmp_path,
        runner=onex,
        appender=rows.append,
        sink=sink,
        environment=settings,
        trigger=trigger,
        sleeper=pauses.append,
    )
    return handler, rows, sink


def test_golden_chain_scenario_r1_declares_its_schedule_and_topic() -> None:
    contract = yaml.safe_load(
        files("omnimarket.nodes.node_delegation_scenario_r1_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    assert contract["name"] == "node_delegation_scenario_r1_effect"
    assert contract["terminal_event"] == TERMINAL
    assert contract["externally_consumed_topics"] == [TERMINAL]
    assert RUNTIME.cadence.value == "hourly"
    # The lane is the one the green-days and readiness readers declare for R1.
    assert RUNTIME.lane == "node_delegation_scenario_r1"
    schedule = load_schedule()
    assert schedule.calendar == "*-*-* *:05:00 UTC"
    service, timer = render_systemd(
        schedule,
        node_module="omnimarket.nodes.node_delegation_scenario_r1_effect",
        omni_root=Path("/srv/registry"),
        home=Path("/srv/user"),
        python=Path("/usr/bin/python3"),
        environment={"ONEX_HOST_NAME": "lab-host"},
    )
    assert (
        "ExecStart=/usr/bin/python3 -m omnimarket.nodes.node_delegation_scenario_r1_effect run\n"
        in service
    )
    assert "EnvironmentFile=-/srv/user/.config/onex/scenario-r1.env\n" in service
    assert "OnCalendar=*-*-* *:05:00 UTC\n" in timer
    assert "Persistent=false\n" in timer


def test_golden_chain_scenario_r1_passes_writes_one_row_and_emits_one_event(
    tmp_path: Path,
) -> None:
    onex = ScriptedOnex()
    handler, rows, sink = _run(tmp_path, onex)
    result = handler.handle(ModelScenarioR1RunCommand())
    assert result.conclusion is EnumScenarioConclusion.SUCCESS
    assert result.assertions == (
        "+settings_present",
        "+fresh_home",
        "+keyless_refused",
        "+onboarded",
        "+delegated_on_own_key",
        "+names_provider_and_model",
        "+endpoint_is_provider_host",
        "+no_omninode_contact",
        "+key_not_echoed",
    )
    assert result.slot_start == datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    assert len(rows) == 1
    assert (
        " | STATUS | lane=node_delegation_scenario_r1 | ticket=OMN-27762 | " in rows[0]
    )
    assert (
        "scenario=R1 | slot=2026-12-17T09:00:00Z | trigger=schedule | conclusion=success"
        in rows[0]
    )
    parsed = from_status_row(rows[0])
    assert parsed is not None
    assert parsed.scenario_id == "R1"
    assert parsed.conclusion is EnumScenarioConclusion.SUCCESS
    assert [topic for topic, _ in sink.events] == [TERMINAL]
    assert sink.events[0][1]["conclusion"] == "success"


def test_golden_chain_scenario_r1_keeps_the_key_on_stdin_only(tmp_path: Path) -> None:
    onex = ScriptedOnex()
    handler, rows, sink = _run(tmp_path, onex)
    handler.run()
    assert onex.stdin.count(KEY + "\n") == 1
    assert all(KEY not in " ".join(call) for call in onex.calls)
    delegates = [call for call in onex.calls if call[0] == "delegate"]
    assert len(delegates) == 2
    for delegate in delegates:
        assert delegate[delegate.index("--bus") : delegate.index("--bus") + 4] == [
            "--bus",
            "inmemory",
            "--locus",
            "in-process",
        ]
    assert KEY not in rows[0]
    assert KEY not in json.dumps(sink.events)


def test_golden_chain_scenario_r1_starts_from_a_fresh_home_every_run(
    tmp_path: Path,
) -> None:
    handler, _, _ = _run(tmp_path, ScriptedOnex())
    stale = handler.work_home / "left-over"
    stale.parent.mkdir(parents=True)
    stale.write_text("x", encoding="utf-8")
    handler.run()
    assert not stale.exists()


def test_golden_chain_scenario_r1_a_manual_run_is_marked_manual(tmp_path: Path) -> None:
    handler, rows, _ = _run(
        tmp_path, ScriptedOnex(), trigger=EnumScenarioTrigger.MANUAL
    )
    handler.run()
    assert "trigger=manual" in rows[0]


def test_golden_chain_scenario_r1_repeats_a_delegation_the_provider_rate_limited(
    tmp_path: Path,
) -> None:
    slept: list[float] = []
    handler, _, _ = _run(tmp_path, ScriptedOnex(throttled_runs=2), slept=slept)
    result = handler.run()
    assert result.conclusion is EnumScenarioConclusion.SUCCESS
    assert slept == [45, 90]


def test_error_chain_scenario_r1_a_provider_that_keeps_rate_limiting_ends_red_and_says_so(
    tmp_path: Path,
) -> None:
    handler, _, _ = _run(tmp_path, ScriptedOnex(throttled_runs=9))
    result = handler.run()
    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-delegated_on_own_key" in result.assertions
    assert "provider rate limited every attempt" in result.detail


@pytest.mark.parametrize(
    ("brk", "reds"),
    [
        ("keyless_accepted", ["-keyless_refused"]),
        # No registration leaves the keyed delegation with nothing to run on: every assertion that reads it follows.
        (
            "onboarding_fails",
            [
                "-onboarded",
                "-delegated_on_own_key",
                "-names_provider_and_model",
                "-endpoint_is_provider_host",
            ],
        ),
        ("leaves_provider", ["-names_provider_and_model"]),
        ("wrong_model", ["-names_provider_and_model"]),
        ("wrong_host", ["-endpoint_is_provider_host"]),
        ("omninode_contact", ["-no_omninode_contact"]),
        ("key_echoed", ["-key_not_echoed"]),
    ],
)
def test_error_chain_scenario_r1_break_names_the_assertion_it_catches(
    tmp_path: Path, brk: str, reds: list[str]
) -> None:
    handler, rows, sink = _run(tmp_path, ScriptedOnex(brk))
    result = handler.run()
    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert [item for item in result.assertions if item.startswith("-")] == reds
    assert "conclusion=failure" in rows[0]
    assert reds[0].lstrip("-") in rows[0]
    assert sink.events[0][1]["conclusion"] == "failure"
    assert KEY not in rows[0]
    # The same scripted product without the break is green: the break is what turned it red.
    clean, _, _ = _run(tmp_path / "clean", ScriptedOnex())
    assert clean.run().conclusion is EnumScenarioConclusion.SUCCESS


@pytest.mark.parametrize("missing", [RUNTIME.key_env, RUNTIME.model_env])
def test_error_chain_scenario_r1_a_missing_setting_is_a_failure_that_runs_no_command(
    tmp_path: Path, missing: str
) -> None:
    onex = ScriptedOnex()
    settings = {k: v for k, v in SETTINGS.items() if k != missing}
    handler, rows, sink = _run(tmp_path, onex, settings=settings)
    result = handler.run()
    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert result.assertions == ("-settings_present",)
    assert missing in result.detail
    assert onex.calls == []
    assert len(rows) == 1
    assert len(sink.events) == 1


def test_error_chain_scenario_r1_a_command_that_raises_is_a_failure_not_a_crash(
    tmp_path: Path,
) -> None:
    class Raising(ScriptedOnex):
        def run(
            self,
            argv: Sequence[str],
            *,
            stdin: str | None,
            home: Path,
            timeout_seconds: int,
        ) -> ModelCommandOutcome:
            raise OSError("no such command")

    handler, rows, _ = _run(tmp_path, Raising())
    result = handler.run()
    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert "-unexpected_error" in result.assertions
    assert len(rows) == 1


def test_error_chain_scenario_r1_a_bus_emit_that_fails_raises_after_the_row_is_written(
    tmp_path: Path,
) -> None:
    class BrokenSink:
        def emit(self, topic: str, payload: Mapping[str, object]) -> None:
            raise RuntimeError("the bus emit failed")

    rows: list[str] = []
    handler = make_handler(
        tmp_path, runner=ScriptedOnex(), appender=rows.append, sink=BrokenSink()
    )
    with pytest.raises(RuntimeError, match="bus emit"):
        handler.run()
    assert len(rows) == 1


def test_error_chain_scenario_r1_with_no_ledger_route_refuses_to_build(
    tmp_path: Path,
) -> None:
    with pytest.raises(RuntimeError, match=RUNTIME.ledger_append_command_env):
        build_runner({RUNTIME.home_env: str(tmp_path), **SETTINGS})


def test_golden_chain_scenario_r1_runs_through_the_bus_commands_the_environment_names(
    tmp_path: Path,
) -> None:
    script = tmp_path / "fake_bus.py"
    script.write_text(
        "import json, sys\n"
        "if sys.argv[1] == 'append':\n"
        "    open(sys.argv[2], 'a').write(sys.stdin.read())\n"
        "    print(json.dumps({'status': 'accepted', 'message': 'ok'}))\n"
        "else:\n"
        "    open(sys.argv[2], 'a').write(sys.argv[3] + '\\n' + sys.stdin.read())\n",
        encoding="utf-8",
    )
    appended, emitted = tmp_path / "appended.txt", tmp_path / "emitted.txt"
    runner = build_runner(
        {
            **SETTINGS,
            RUNTIME.home_env: str(tmp_path / "registry"),
            RUNTIME.ledger_append_command_env: f"{sys.executable} {script} append {appended}",
            RUNTIME.bus_emit_command_env: f"{sys.executable} {script} emit {emitted}",
            RUNTIME.host_env: "lab-host",
            "PATH": "/nonexistent",
        }
    )
    result = runner.run()
    # No onex on the path: every assertion after the settings is red, and the result still reached both routes.
    assert result.conclusion is EnumScenarioConclusion.FAILURE
    assert (
        " | STATUS | lane=node_delegation_scenario_r1 | ticket=OMN-27762 | "
        in appended.read_text(encoding="utf-8")
    )
    assert emitted.read_text(encoding="utf-8").startswith(TERMINAL)
    journal = tmp_path / "registry" / RUNTIME.event_journal_relpath
    assert (
        json.loads(journal.read_text(encoding="utf-8").splitlines()[0])["topic"]
        == TERMINAL
    )
