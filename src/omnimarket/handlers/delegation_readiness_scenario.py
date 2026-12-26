# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The run skeleton the probe-ladder readiness scenario nodes share (OMN-23173).

One run: build the scenario's legs, run them, compare typed fields (never a model's judgment), then write one ledger
STATUS row (the row the green-days reading counts) and emit the same result on the bus. A configured dev readiness
wait can skip the run before any assertions. The row is written before the bus emit, so an emit that fails
raises after the row exists.

A scenario node subclasses ``ReadinessScenarioBase`` and implements ``_scenario``; everything it needs (contract
runtime block, ledger route, event sink, transport, clock) is injected.
"""

from __future__ import annotations

import argparse
import json
import os
import shlex
import socket
import sys
import time
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol
from urllib.error import URLError

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers import delegation_scenario_runtime as runtime_parts
from omnimarket.handlers.delegation_readiness_probe import (
    LoopbackStubServers,
    ProtocolLegTransport,
    ScriptedLegTransport,
)
from omnimarket.handlers.delegation_scenario_runtime import (
    LedgerAppender,
    ModelScenarioSchedule,
    ProtocolScenarioEventSink,
    ScenarioLedgerQueuedError,
    build_event_sink,
    bus_appender,
    write_atomic,
)
from omnimarket.handlers.delegation_scenario_settings import (
    ProtocolSettingStore,
    fill_overlay_settings,
)
from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.model_delegation_scenario import (
    SCENARIO_ID_PATTERN,
    EnumScenarioCadence,
    EnumScenarioConclusion,
    EnumScenarioTrigger,
    ModelScenarioResult,
    floor_to_slot,
)
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)

DETAIL_LIMIT = 2000
Clock = Callable[[], datetime]


class ModelDevReadiness(BaseModel):
    """The dev readiness route and polling budget for a scheduled scenario."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Name of the environment variable that carries the lab host-table row name of the dev host.
    host_env: str = Field(min_length=1)
    #: Name of the environment variable that carries the port dev answers /ready on (OMN-27963): no port is typed here.
    port_env: str = Field(min_length=1)
    wait_seconds: int = Field(gt=0)
    poll_seconds: int = Field(gt=0)


class ModelReadinessRuntime(BaseModel):
    """The keys every probe-ladder scenario node declares in the ``runtime`` block of its contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    home_env: str = Field(min_length=1)
    ledger_append_command_env: str = Field(min_length=1)
    ledger_append_timeout_seconds: int = Field(ge=1)
    #: The append command's receipt wait (``--timeout-s``), below the limit above so the command answers pending
    #: before that limit kills it (OMN-27963). Absent, the command keeps its own default.
    ledger_append_receipt_wait_seconds: int | None = Field(default=None, ge=1)
    host_env: str = Field(min_length=1)
    bus_emit_command_env: str = Field(min_length=1)
    event_journal_relpath: str = Field(min_length=1)
    bus_emit_timeout_seconds: int = Field(ge=1)
    scenario_id: str = Field(pattern=SCENARIO_ID_PATTERN)
    cadence: EnumScenarioCadence
    ticket: str = Field(pattern=r"^OMN-\d+$")
    lane: str = Field(min_length=1)
    actor: str = Field(min_length=1)
    work_relpath: str = Field(min_length=1)
    #: ``loopback`` runs every rung as a stub HTTP server called by the real delegation effect; ``inmemory`` scripts
    #: each rung's typed reply (the default for unit runs).
    leg_backend: Literal["loopback", "inmemory"]
    #: The interface the loopback stub servers bind and the rung URLs name.
    loopback_host: str = Field(min_length=1)
    probe_tenant_slug: str = Field(min_length=1)
    #: The committed inputs file, relative to the node directory.
    inputs_relpath: str = Field(min_length=1)
    #: The settings overlay (OMN-23602), relative to the node directory: where each run variable is found by existing name.
    settings_overlay_relpath: str | None = None
    dev_readiness: ModelDevReadiness | None = None

    @model_validator(mode="after")
    def _receipt_wait_ends_inside_the_limit(self) -> ModelReadinessRuntime:
        wait = self.ledger_append_receipt_wait_seconds
        if wait is not None and wait >= self.ledger_append_timeout_seconds:
            raise ValueError(
                "ledger_append_receipt_wait_seconds must be below ledger_append_timeout_seconds"
            )
        return self


def with_receipt_wait(argv: Sequence[str], wait_seconds: int | None) -> list[str]:
    """The append command with its receipt wait, unless none is declared or the command names its own."""
    if wait_seconds is None or any(
        arg.split("=", 1)[0] == "--timeout-s" for arg in argv
    ):
        return list(argv)
    return [*argv, "--timeout-s", str(wait_seconds)]


def read_contract(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} is not a contract")
    return loaded


def load_schedule(path: Path) -> ModelScenarioSchedule:
    return ModelScenarioSchedule.model_validate(read_contract(path)["schedule"])


def load_terminal_topic(path: Path) -> str:
    return str(read_contract(path)["terminal_event"])


_TRANSPORT_BY_BACKEND: dict[str, Callable[[str], ProtocolLegTransport]] = {
    "loopback": LoopbackStubServers,
    "inmemory": ScriptedLegTransport,
}


def build_transport(backend: str, host: str) -> ProtocolLegTransport:
    return _TRANSPORT_BY_BACKEND[backend](host)


def _probe_ready(url: str, timeout: float) -> bool:
    """Return True when one GET of the readiness URL answers 200, bypassing proxies."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            return bool(response.status == 200)
    except (URLError, OSError):
        return False


def wait_for_dev_readiness(
    settings: ModelDevReadiness,
    environment: Mapping[str, str],
    responders_present: Callable[[], bool] | None = None,
) -> bool:
    """Poll the declared dev host until /ready answers 200 or the budget expires.

    ``/ready`` answers 200 while the runtime is still rejoining its consumer groups after a redeploy, so a scenario that
    sends to a node on the bus can start before that node has a consumer and read a timeout (h053 R8 and R9, 2026-12-08).
    When ``responders_present`` is given, the wait goes on after ``/ready`` answers until it returns True or the budget
    expires. A responder that never returns does not turn the run into a skip: the answer stays True, so the scenario runs
    and records its own failure instead of hiding an outage as ``dev-not-ready``.
    """
    host_name = environment.get(settings.host_env, "").strip()
    port_text = environment.get(settings.port_env, "").strip()
    missing = [
        name
        for name, value in (
            (settings.host_env, host_name),
            (settings.port_env, port_text),
        )
        if not value
    ]
    if missing:
        raise RuntimeError(
            f"dev readiness address is not configured: set {' and '.join(missing)}"
        )
    if not (port_text.isdecimal() and 0 < int(port_text) <= 65535):
        raise RuntimeError(f"{settings.port_env} {port_text!r} is not a port")
    try:
        hosts = resolve_lab_hosts_table(environment).hosts
    except NodeOverlayError as exc:
        raise RuntimeError(f"cannot resolve dev readiness host: {exc}") from exc
    host = next((row for row in hosts if row.name == host_name), None)
    if host is None:
        raise RuntimeError(f"dev readiness host {host_name} is undeclared")
    urls = [
        f"http://{target}:{int(port_text)}/ready"
        for target in (host.target, *host.fallback_targets)
    ]
    deadline = time.monotonic() + settings.wait_seconds
    while (remaining := deadline - time.monotonic()) > 0:
        next_poll = time.monotonic() + settings.poll_seconds
        for url in urls:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if (
                _probe_ready(url, min(remaining, settings.poll_seconds))
                and time.monotonic() <= deadline
            ):
                return _wait_for_responders(
                    responders_present, deadline, settings.poll_seconds
                )
        delay = min(deadline, next_poll) - time.monotonic()
        if delay > 0:
            time.sleep(delay)
    return False


def _wait_for_responders(
    responders_present: Callable[[], bool] | None, deadline: float, poll_seconds: int
) -> bool:
    """Poll ``responders_present`` until it holds or the deadline passes; the dev host itself already answered ready."""
    while responders_present is not None and not responders_present():
        delay = min(float(poll_seconds), deadline - time.monotonic())
        if delay <= 0:
            break
        time.sleep(delay)
    return True


class ReadinessScenarioBase(ABC):
    """Run one readiness scenario, write its STATUS row and emit its result on the bus."""

    def __init__(
        self,
        runtime: ModelReadinessRuntime,
        *,
        home: Path,
        environment: Mapping[str, str],
        appender: LedgerAppender,
        sink: ProtocolScenarioEventSink,
        terminal_topic: str,
        transport_factory: Callable[[], ProtocolLegTransport],
        trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
        clock: Clock = lambda: datetime.now(UTC),
        check_dev_ready: bool = False,
        responders_present: Callable[[], bool] | None = None,
    ) -> None:
        self._responders_present = responders_present
        self._runtime = runtime
        self._home = home
        self._environment = environment
        self._append = appender
        self._sink = sink
        self._topic = terminal_topic
        self._transport_factory = transport_factory
        self._trigger = trigger
        self._clock = clock
        self._check_dev_ready = check_dev_ready

    @property
    def work_dir(self) -> Path:
        return self._home / self._runtime.work_relpath

    def run(self) -> ModelScenarioResult:
        now = self._clock()
        assertions: list[str] = []
        readiness = self._runtime.dev_readiness
        if self._check_dev_ready and readiness is None:
            raise RuntimeError("dev readiness is missing from the scenario contract")
        if (
            self._check_dev_ready
            and readiness is not None
            and not wait_for_dev_readiness(
                readiness, self._environment, self._responders_present
            )
        ):
            conclusion = EnumScenarioConclusion.SKIPPED
            detail = "dev-not-ready"
        else:
            try:
                detail = self._scenario(assertions)
            except Exception as exc:
                assertions.append("-unexpected_error")
                detail = f"{type(exc).__name__}: {exc}"
            conclusion = (
                EnumScenarioConclusion.SUCCESS
                if assertions and all(item.startswith("+") for item in assertions)
                else EnumScenarioConclusion.FAILURE
            )
        result = ModelScenarioResult(
            scenario_id=self._runtime.scenario_id,
            slot_start=floor_to_slot(now, self._runtime.cadence),
            trigger=self._trigger,
            conclusion=conclusion,
            recorded_at=now,
            assertions=tuple(assertions),
            detail=detail[:DETAIL_LIMIT],
        )
        try:
            self._append(
                result.to_status_row(
                    lane=self._runtime.lane,
                    ticket=self._runtime.ticket,
                    actor=self._runtime.actor,
                )
            )
        except ScenarioLedgerQueuedError:
            if conclusion is not EnumScenarioConclusion.SKIPPED:
                raise
        self._sink.emit(self._topic, result.model_dump(mode="json"))
        return result

    @abstractmethod
    def _scenario(self, assertions: list[str]) -> str:
        """Append ``+name`` / ``-name`` for every assertion and return the detail text."""


def build_scenario(
    handler_class: Callable[..., ReadinessScenarioBase],
    runtime: ModelReadinessRuntime,
    *,
    contract_path: Path,
    env: Mapping[str, str] | None,
    trigger: EnumScenarioTrigger,
    settings_store: ProtocolSettingStore | None = None,
    settings_home: Path | None = None,
) -> ReadinessScenarioBase:
    """The production wiring: the registry home, the bus commands and the contract's leg backend.

    The run's settings the node's overlay names are filled from the existing names they live under (OMN-23602).
    """
    environment = fill_overlay_settings(
        dict(os.environ if env is None else env),
        runtime.settings_overlay_relpath,
        node_dir=contract_path.parent,
        store=settings_store,
        home=settings_home,
    )
    append_argv = shlex.split(environment.get(runtime.ledger_append_command_env, ""))
    if not append_argv:
        raise RuntimeError(
            f"{runtime.ledger_append_command_env} is not set; the result has no ledger route"
        )
    host = environment.get(runtime.host_env, "").strip() or socket.gethostname()
    home = Path(environment[runtime.home_env])
    backend = runtime.leg_backend
    loopback_host = runtime.loopback_host
    return handler_class(
        runtime,
        home=home,
        environment=environment,
        appender=bus_appender(
            CommandLedgerAppender(
                with_receipt_wait(
                    append_argv, runtime.ledger_append_receipt_wait_seconds
                ),
                runtime.lane,
                host,
                runtime.ledger_append_timeout_seconds,
            )
        ),
        sink=build_event_sink(
            environment,
            command_env=runtime.bus_emit_command_env,
            journal=home / runtime.event_journal_relpath,
            requested_by=runtime.lane,
            timeout_seconds=runtime.bus_emit_timeout_seconds,
        ),
        terminal_topic=load_terminal_topic(contract_path),
        transport_factory=lambda: build_transport(backend, loopback_host),
        trigger=trigger,
    )


def scenario_main(
    argv: Sequence[str] | None,
    *,
    prog: str,
    node_module: str,
    scenario_id: str,
    schedule: ModelScenarioSchedule,
    build: Callable[[EnumScenarioTrigger], ProtocolScenarioRunner],
) -> int:
    """``run`` runs the scenario once; ``schedule install|uninstall`` manages the node's own timer."""
    parser = argparse.ArgumentParser(prog=prog)
    verbs = parser.add_subparsers(dest="verb", required=True)
    run = verbs.add_parser("run", help=f"run scenario {scenario_id} once")
    run.add_argument("--manual", action="store_true", help="mark the run manual")
    sched = verbs.add_parser("schedule", help="install or remove the node's timer")
    sched.add_argument("action", choices=("install", "uninstall"))
    sched.add_argument("--python", default=sys.executable)
    args = parser.parse_args(argv)

    if args.verb == "run":
        trigger = (
            EnumScenarioTrigger.MANUAL if args.manual else EnumScenarioTrigger.SCHEDULE
        )
        result = build(trigger).run()
        sys.stdout.write(result.model_dump_json(indent=2) + "\n")
        return 0 if result.conclusion.value == "success" else 1

    home = Path.home()
    if args.action == "uninstall":
        return runtime_parts.uninstall_schedule(schedule, home=home)
    return runtime_parts.install_schedule(
        schedule,
        node_module=node_module,
        omni_root=Path(os.environ["OMNI_HOME"]),
        home=home,
        python=Path(args.python),
    )


class ProtocolScenarioRunner(Protocol):
    """What a tick needs of a scenario: one run that returns the typed result."""

    def run(self) -> ModelScenarioResult: ...


ScenarioTickBuild = Callable[
    [Mapping[str, str], EnumScenarioTrigger], ProtocolScenarioRunner
]


def _write_last_run(path: Path, record: dict[str, object]) -> None:
    """Preserve the last success time and count skips across separate invocations."""
    previous: object = None
    with suppress(OSError, ValueError):
        previous = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(previous, dict) or previous.get("scenario") != record["scenario"]:
        previous = {}
    previous_conclusion = previous.get("conclusion")
    last_success = previous.get("last_success_at")
    if previous_conclusion == EnumScenarioConclusion.SUCCESS:
        last_success = previous.get("ran_at")
    if record["conclusion"] == EnumScenarioConclusion.SUCCESS:
        last_success = record["ran_at"]
    if isinstance(last_success, str):
        record["last_success_at"] = last_success
    if record["conclusion"] == EnumScenarioConclusion.SKIPPED:
        prior_skips = previous.get("consecutive_skips", 1)
        record["consecutive_skips"] = (
            prior_skips + 1
            if previous_conclusion == EnumScenarioConclusion.SKIPPED
            and type(prior_skips) is int
            and prior_skips > 0
            else 1
        )
    write_atomic(path, json.dumps(record, sort_keys=True))


def scenario_tick_main(
    argv: Sequence[str] | None,
    *,
    prog: str,
    scenario_id: str,
    home_env: str,
    build: ScenarioTickBuild,
) -> int:
    """One scheduled tick the registry installer renders (OMN-23454): run the scenario once as a SCHEDULE run.

    The installer calls ``--omni-home <root> --state-dir <dir>``. The environment is the process environment with the home
    set (under the contract's ``home_env``) to the root; the result goes to the ledger and the bus through the scenario's own wiring and to stdout, and
    ``<state-dir>/last-run.json`` holds the conclusion. A run that refuses (no ledger route) exits 65 and records ``refused``.
    """
    parser = argparse.ArgumentParser(prog=prog)
    parser.add_argument("--omni-home", dest="registry_root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    environment: dict[str, str] = dict(os.environ)  # ONEX_FLAG_EXEMPT
    environment[home_env] = str(args.registry_root)
    record: dict[str, object] = {
        "scenario": scenario_id,
        "ran_at": datetime.now(UTC).isoformat(),
    }
    try:
        result = build(environment, EnumScenarioTrigger.SCHEDULE).run()
    except RuntimeError as exc:
        sys.stderr.write(f"{prog}: {exc}\n")
        record.update(conclusion="refused", refused=str(exc))
        _write_last_run(args.state_dir / "last-run.json", record)
        return 65
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    record["conclusion"] = result.conclusion.value
    _write_last_run(args.state_dir / "last-run.json", record)
    return (
        0
        if result.conclusion
        in (EnumScenarioConclusion.SUCCESS, EnumScenarioConclusion.SKIPPED)
        else 1
    )
