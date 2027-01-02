# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerScenarioR2 and HandlerSubprocessCommand are built by the node CLI factory with the contract runtime block, not routed by handler_routing or imported by name
"""Scenario R2, a local model added after onboarding (OMN-23172, readiness plan 2.2).

One run, in a fresh home directory:

1. onboard with one key: ``onex models add <provider> --model <m>`` (the key on stdin);
2. a URL that does not answer is refused by ``add local`` and writes no route (the falsifier of the add);
3. ``onex models add local --url <first> --model <id>``;
4. ``onex models list --json`` names the key's provider and the local provider with the model id;
5. ``onex delegate ... --backend-id local-url --json``: the accepted attempt's backend and model are the local ones;
6. a second ``add local`` and ``onex models list --json``: both local models are listed, in the order added.

Every assertion compares fields or bytes of the command output; no model judges a pass. A setting that is missing, a
command that cannot run and an exception are failures, never a skip. The result goes to the ledger first (one STATUS row,
the row the green-days reading counts) and then to the bus; a bus emit that fails raises after the row is written.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

import yaml
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.delegation_readiness_scenario import with_receipt_wait
from omnimarket.handlers.delegation_scenario_runtime import (
    LedgerAppender,
    ModelScenarioSchedule,
    ProtocolScenarioEventSink,
    build_event_sink,
    bus_appender,
)
from omnimarket.models.model_delegation_scenario import (
    SCENARIO_ID_PATTERN,
    EnumScenarioCadence,
    EnumScenarioConclusion,
    EnumScenarioTrigger,
    ModelLedgerAppendLimits,
    ModelScenarioR2RunCommand,
    ModelScenarioResult,
    floor_to_slot,
)
from omnimarket.models.model_scenario_command_outcome import ModelCommandOutcome
from omnimarket.nodes.node_reading_writer_effect.adapters.ledger_adapters import (
    CommandLedgerAppender,
)
from omnimarket.protocols.protocol_scenario_command_runner import (
    ProtocolScenarioCommandRunner,
)

CONTRACT_PATH = Path(__file__).resolve().parents[1] / "contract.yaml"
NODE_NAME = "node_delegation_scenario_r2_effect"
NODE_MODULE = f"omnimarket.nodes.{NODE_NAME}"
DETAIL_LIMIT = 240

Clock = Callable[[], datetime]


class ModelOnboarding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    provider_env: str = Field(min_length=1)
    #: The variable naming the provider's own endpoint, for a provider the product cannot address by itself; none for a
    #: first-class provider, whose endpoints the product knows.
    provider_url_env: str | None = None
    key_env: str = Field(min_length=1)
    model_env: str = Field(min_length=1)


class ModelScenarioR2Runtime(ModelLedgerAppendLimits):
    """The contract's ``runtime`` block."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    home_env: str = Field(min_length=1)
    ledger_append_command_env: str = Field(min_length=1)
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
    onex_command: tuple[str, ...] = Field(min_length=1)
    command_timeout_seconds: int = Field(ge=1)
    onboarding: ModelOnboarding
    local_first_env: str = Field(min_length=1)
    local_second_env: str = Field(min_length=1)
    dead_url_env: str = Field(min_length=1)
    secret_store_folder: str = Field(min_length=1)
    #: The settings overlay (OMN-23602), relative to the node directory: where each setting is found by existing name.
    settings_overlay_relpath: str | None = None
    local_backend_id: str = Field(min_length=1)
    delegate_task_type: str = Field(min_length=1)
    delegate_prompt: str = Field(min_length=1)
    #: Transport flags of the pinned delegation: a customer machine runs it in process, with no shared bus.
    delegate_args: tuple[str, ...] = ()


CLI_MODULE = "omnibase_core.cli.cli_commands"
DISPATCH_VENV_ENV = "ONEX_DISPATCH_VENV"
DISPATCH_VENV_DIRNAME = ".onex-dispatch-venv"


def _dispatch_interpreter(source: Mapping[str, str]) -> Path | None:
    """The registry's dispatch interpreter, the one the registry launcher execs, or ``None`` when this host has none."""
    declared = source.get(DISPATCH_VENV_ENV, "").strip()
    registry = source.get("OMNI_HOME", "").strip()
    venv = (
        Path(declared)
        if declared
        else (Path(registry) / DISPATCH_VENV_DIRNAME if registry else None)
    )
    if venv is None:
        return None
    interpreter = venv / "bin" / "python"
    return interpreter if interpreter.is_file() else None


def _holds_onex_launcher(directory: str) -> bool:
    return bool(directory) and (Path(directory) / "onex").is_file()


class HandlerSubprocessCommand:
    """The real backend: the command in an environment that holds only the scenario's home and the search path.

    ``onex`` runs as a customer machine runs it, with no registry workspace bound (OMN-23172). The registry launcher
    exports the registry workspace root, and with it a model add's own test delegation takes that workspace's shared-bus
    transport, which the scenario's fresh home (no lane identity) is refused before dispatch; since OMN-26620 a failed
    test saves nothing, so every add of the run was lost. The command therefore runs as the dispatch interpreter's CLI
    module, and the child's search path holds no ``onex`` launcher, so the add's inner delegation resolves the module
    launcher as well. The child names no overlay root either: the customer-path readers read the settings store only
    (OMN-27465), so a root named in a fresh home leaves the ``local`` tier empty while the lab overlay's placed backend
    still names ``local-coder`` as its fallback rung, and every delegation of the child is refused (ONEX_CORE_041).
    """

    def __init__(self, environment: Mapping[str, str] | None = None) -> None:
        source = os.environ if environment is None else environment  # ONEX_FLAG_EXEMPT
        # ``uv run`` puts the project environment's bin first; the ``onex`` there lacks the ``models`` command the
        # scenario drives, so the child resolves the registry launcher instead (OMN-23172).
        project_bin = source.get("VIRTUAL_ENV", "").rstrip("/") + "/bin"
        entries = [
            entry
            for entry in source.get("PATH", "").split(":")
            if not (source.get("VIRTUAL_ENV") and entry.rstrip("/") == project_bin)
        ]
        interpreter = _dispatch_interpreter(source)
        self._launcher: tuple[str, ...] = (
            (str(interpreter), "-m", CLI_MODULE) if interpreter is not None else ()
        )
        if self._launcher:
            entries = [entry for entry in entries if not _holds_onex_launcher(entry)]
        self._path = ":".join(entries)

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: str | None,
        home: Path,
        timeout_seconds: int,
    ) -> ModelCommandOutcome:
        command = (
            [*self._launcher, *argv[1:]]
            if self._launcher and argv and argv[0] == "onex"
            else list(argv)
        )
        try:
            done = subprocess.run(
                command,
                input=stdin,
                capture_output=True,
                text=True,
                timeout=timeout_seconds,
                check=False,
                # The child runs in the scenario's fresh home: the unit's working directory is the registry root, and
                # the delegate's read-only file tools read it, which pushed the pinned local-url request past the
                # served model's context slot (OMN-23172).
                cwd=home,
                env={
                    "HOME": str(home),
                    "PATH": self._path,
                    # Receipts of the scenario's own delegations stay in its fresh home.
                    "ONEX_STATE_DIR": str(home / ".onex_state"),
                },
            )
        except FileNotFoundError as exc:
            return ModelCommandOutcome(returncode=127, stderr=str(exc))
        except subprocess.TimeoutExpired:
            return ModelCommandOutcome(returncode=124, stderr="timed out")
        return ModelCommandOutcome(
            returncode=done.returncode, stdout=done.stdout, stderr=done.stderr
        )


def _contract(path: Path) -> dict[str, object]:
    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(loaded, dict):
        raise ValueError(f"{path} is not a contract")
    return loaded


def load_runtime(path: Path = CONTRACT_PATH) -> ModelScenarioR2Runtime:
    return ModelScenarioR2Runtime.model_validate(_contract(path)["runtime"])


def load_schedule(path: Path = CONTRACT_PATH) -> ModelScenarioSchedule:
    return ModelScenarioSchedule.model_validate(_contract(path)["schedule"])


def load_terminal_topic(path: Path = CONTRACT_PATH) -> str:
    return str(_contract(path)["terminal_event"])


def _documents(text: str) -> list[dict[str, object]]:
    """Every line of ``text`` that is a JSON object, in order."""
    found: list[dict[str, object]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            found.append(parsed)
    return found


def _listing(outcome: ModelCommandOutcome) -> dict[str, dict[str, object]] | None:
    """``onex models list --json`` as rows keyed by provider, or ``None`` when it did not list."""
    if outcome.returncode != 0:
        return None
    rows = {
        str(row["provider"]): row
        for row in _documents(outcome.stdout)
        if "provider" in row
    }
    return rows or None


def _local_models(
    listing: dict[str, dict[str, object]] | None,
) -> tuple[str, ...] | None:
    if listing is None or "local" not in listing:
        return None
    row = listing["local"]
    models = row.get("models")
    if not row.get("set_up") or not isinstance(models, list):
        return ()
    return tuple(str(model) for model in models)


def _attempts(node: object, depth: int = 0) -> list[dict[str, object]]:
    """The ``attempts`` list of a delegate receipt, wherever the receipt nests its terminal payload."""
    if depth > 6:
        return []
    if isinstance(node, dict):
        attempts = node.get("attempts")
        if isinstance(attempts, list):
            return [a for a in attempts if isinstance(a, dict)]
        for value in node.values():
            found = _attempts(value, depth + 1)
            if found:
                return found
    return []


def _accepted_attempt(outcome: ModelCommandOutcome) -> dict[str, object] | None:
    """The attempt the quality gate accepted, from the receipt a delegate printed; ``None`` when there is none."""
    for document in reversed(_documents(outcome.stdout)):
        for attempt in _attempts(document):
            if attempt.get("acceptance_decision") == "accept":
                return attempt
    return None


def _pair(value: str) -> tuple[str, str] | None:
    url, _, model = value.partition("|")
    return (url.strip(), model.strip()) if url.strip() and model.strip() else None


class ModelLocalServer(BaseModel):
    """One local chat server that answered: its base URL and the model id it lists."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    base_url: str = Field(min_length=1)
    model_id: str = Field(min_length=1)


class ModelLocalServerPool(BaseModel):
    """The local servers that answered, least busy first: the pool handler's dispatch response."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    servers: tuple[ModelLocalServer, ...]


class ProtocolLocalServerPool(Protocol):
    """The lab's local servers that answer now, least busy first (the product's local tier)."""

    def live_servers(self) -> tuple[ModelLocalServer, ...]: ...


def _origin(url: str) -> str:
    return url.strip().rstrip("/")


#: The model ids the server at a base URL lists, or ``None`` when it does not answer a model list.
ModelLister = Callable[[str], Sequence[str] | None]
#: The waiting-request count of each server origin it is asked about, or ``None`` for a server whose queue could not be read.
LoadReader = Callable[[Sequence[str]], Mapping[str, int | None]]


class HandlerScenarioR2:
    """Run scenario R2 once, write its STATUS row and emit its result on the bus."""

    def __init__(
        self,
        runtime: ModelScenarioR2Runtime,
        *,
        home: Path,
        environment: Mapping[str, str],
        runner: ProtocolScenarioCommandRunner,
        appender: LedgerAppender,
        sink: ProtocolScenarioEventSink,
        terminal_topic: str | None = None,
        trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
        clock: Clock = lambda: datetime.now(UTC),
        pool: ProtocolLocalServerPool | None = None,
        lister: ModelLister | None = None,
        load: LoadReader | None = None,
    ) -> None:
        self._pool = pool
        self._lister = lister
        self._load = load
        self._runtime = runtime
        self._home = home
        self._environment = environment
        self._runner = runner
        self._append = appender
        self._sink = sink
        self._topic = terminal_topic or load_terminal_topic()
        self._trigger = trigger
        self._clock = clock

    @property
    def work_home(self) -> Path:
        return self._home / self._runtime.work_relpath

    def handle(self, request: ModelScenarioR2RunCommand) -> ModelScenarioResult:
        return self.run()

    def run(self) -> ModelScenarioResult:
        now = self._clock()
        assertions: list[str] = []
        detail = ""
        try:
            detail = self._scenario(assertions)
        except Exception as exc:
            assertions.append("-unexpected_error")
            detail = f"{type(exc).__name__}: {exc}"
        held = all(item.startswith("+") for item in assertions) and bool(assertions)
        result = ModelScenarioResult(
            scenario_id=self._runtime.scenario_id,
            slot_start=floor_to_slot(now, self._runtime.cadence),
            trigger=self._trigger,
            conclusion=EnumScenarioConclusion.SUCCESS
            if held
            else EnumScenarioConclusion.FAILURE,
            recorded_at=now,
            assertions=tuple(assertions),
            detail=detail[:DETAIL_LIMIT],
        )
        self._append(
            result.to_status_row(
                lane=self._runtime.lane,
                ticket=self._runtime.ticket,
                actor=self._runtime.actor,
            )
        )
        self._sink.emit(self._topic, result.model_dump(mode="json"))
        return result

    # -- the scenario ---------------------------------------------------------------------------------------------

    def _settings(self) -> tuple[dict[str, str], list[str]]:
        runtime = self._runtime
        onboarding = runtime.onboarding
        names = {
            "provider": onboarding.provider_env,
            "key": onboarding.key_env,
            "provider_model": onboarding.model_env,
            "local_first": runtime.local_first_env,
            "local_second": runtime.local_second_env,
            "dead_url": runtime.dead_url_env,
        }
        values = {
            key: self._environment.get(name, "").strip() for key, name in names.items()
        }
        values["provider_url"] = (
            self._environment.get(onboarding.provider_url_env, "").strip()
            if onboarding.provider_url_env
            else ""
        )
        missing = [name for key, name in names.items() if not values[key]]
        return values, missing

    def _local_servers(
        self, pinned: tuple[tuple[str, str], tuple[str, str]]
    ) -> tuple[tuple[tuple[str, str], tuple[str, str]], str]:
        """The two local servers the run adds, and where they came from.

        The product reaches a local model through its local tier: the lab servers that answer, least busy first. So the
        run adds the two least busy servers that answer now. A slot the pool cannot fill (fewer than two answer) keeps
        a pinned setting, so a lab with one live server still fails ``both_listed_in_order`` honestly. With no pool
        wired, or a pool that lists none, both settings stand, each with the model id its own server lists (:meth:`_served`).
        """
        if self._pool is None:
            return self._served_pins(pinned), "pinned settings"
        live = [(s.base_url, s.model_id) for s in self._pool.live_servers()]
        if not live:
            return self._served_pins(pinned), "pinned settings"
        taken = {_origin(live[0][0])}
        if len(live) >= 2:
            return (live[0], live[1]), "lab pool"
        spare = next(
            (pair for pair in pinned if _origin(pair[0]) not in taken), pinned[1]
        )
        return (live[0], self._served(spare)), "lab pool (one server answers)"

    def _served(self, pair: tuple[str, str]) -> tuple[str, str]:
        """``pair`` with the model id its server lists, when it lists one other than the pinned id.

        A pinned id is a hint, not the check: a server that now serves another model still answers, and the add's
        test delegation is pinned to a listed id (the product refuses a model the server does not serve). With no
        lister, or a server that lists nothing, the pair stands and the add reports the refusal.
        """
        if self._lister is None:
            return pair
        listed = self._lister(_origin(pair[0]))
        if not listed or pair[1] in listed:
            return pair
        return pair[0], listed[0]

    def _served_pins(
        self, pinned: tuple[tuple[str, str], tuple[str, str]]
    ) -> tuple[tuple[str, str], tuple[str, str]]:
        return self._least_busy_first(
            (self._served(pinned[0]), self._served(pinned[1]))
        )

    def _least_busy_first(
        self, pair: tuple[tuple[str, str], tuple[str, str]]
    ) -> tuple[tuple[str, str], tuple[str, str]]:
        """``pair`` with the server that has fewer waiting requests first, so the pinned delegation goes to it.

        The scenario's ``onex delegate --backend-id local-url`` goes to the first local server added. The pinned pair
        names the lab's two shared model servers, and a busy one holds the delegation past the command timeout (recorded
        2026-12-16: exit 124 with no accepted attempt). A server whose queue cannot be read goes after one that can; a
        tie, or no reader, keeps the declared order.
        """
        if self._load is None:
            return pair
        waiting = self._load([_origin(url) for url, _ in pair])
        ordered = sorted(
            enumerate(pair),
            key=lambda item: (
                (reading := waiting.get(_origin(item[1][0]))) is None,
                reading or 0,
                item[0],
            ),
        )
        return ordered[0][1], ordered[1][1]

    def _scenario(self, assertions: list[str]) -> str:
        runtime = self._runtime
        settings, missing = self._settings()
        if missing:
            assertions.append("-settings_present")
            return "missing settings: " + ", ".join(missing)
        first, second = _pair(settings["local_first"]), _pair(settings["local_second"])
        if first is None or second is None:
            assertions.append("-settings_present")
            return "a local model setting is not <base url>|<model id>"
        assertions.append("+settings_present")
        (first, second), source = self._local_servers((first, second))

        self._fresh_home()
        secret = settings["key"]
        problems: list[str] = []

        def run(*args: str, stdin: str | None = None) -> ModelCommandOutcome:
            outcome = self._runner.run(
                [*runtime.onex_command, *args],
                stdin=stdin,
                home=self.work_home,
                timeout_seconds=runtime.command_timeout_seconds,
            )
            return outcome

        def check(name: str, held: bool, why: str = "") -> None:
            assertions.append(("+" if held else "-") + name)
            if not held and why:
                problems.append(f"{name}: {why}")

        empty = _listing(run("models", "list", "--json"))
        check(
            "fresh_home",
            empty is not None and not any(row.get("set_up") for row in empty.values()),
            "the home already held a provider",
        )

        onboard = [
            "models",
            "add",
            settings["provider"],
            "--model",
            settings["provider_model"],
            "--json",
        ]
        if settings["provider_url"]:
            onboard += ["--url", settings["provider_url"]]
        run(*onboard, stdin=secret + "\n")
        onboarded = (_listing(run("models", "list", "--json")) or {}).get(
            settings["provider"]
        )
        # What the scenario holds is the registration: the add also runs a test delegation through the bus, which a
        # fresh home without a lane identity cannot reach, so the add's exit status is not the assertion.
        listed_models = onboarded.get("models") if onboarded else None
        check(
            "onboarded",
            bool(onboarded and onboarded.get("set_up"))
            and isinstance(listed_models, list)
            and settings["provider_model"] in listed_models,
            f"provider row: {onboarded}",
        )

        dead = run(
            "models",
            "add",
            "local",
            "--url",
            settings["dead_url"],
            "--model",
            first[1],
            "--json",
        )
        after_dead = _local_models(_listing(run("models", "list", "--json")))
        check(
            "dead_url_refused",
            dead.returncode != 0,
            "a URL that does not answer was accepted",
        )
        check(
            "dead_url_wrote_no_route",
            after_dead == (),
            f"local models after: {after_dead}",
        )

        run("models", "add", "local", "--url", first[0], "--model", first[1], "--json")
        listing = _listing(run("models", "list", "--json"))
        check(
            "local_added",
            _local_models(listing) == (first[1],),
            f"local models: {_local_models(listing)}",
        )
        provider_row = (listing or {}).get(settings["provider"])
        check(
            "list_names_both",
            bool(provider_row and provider_row.get("set_up"))
            and _local_models(listing) == (first[1],),
            f"local models: {_local_models(listing)}",
        )

        delegated = run(
            "delegate",
            runtime.delegate_prompt,
            "--task-type",
            runtime.delegate_task_type,
            "--backend-id",
            runtime.local_backend_id,
            *runtime.delegate_args,
            "--json",
        )
        accepted = _accepted_attempt(delegated)
        check(
            "delegated_to_local_url",
            accepted is not None
            and accepted.get("backend_id") == runtime.local_backend_id
            and accepted.get("model_id") == first[1],
            f"exit {delegated.returncode}, accepted attempt: {accepted and accepted.get('backend_id')}",
        )

        run(
            "models", "add", "local", "--url", second[0], "--model", second[1], "--json"
        )
        both = _local_models(_listing(run("models", "list", "--json")))
        check(
            "both_listed_in_order",
            both == (first[1], second[1]),
            f"local models: {both}",
        )
        text = (
            "; ".join(problems) + f"; local servers from: {source}"
            if problems
            else "every assertion held"
        )
        return text.replace(secret, "***")

    def _fresh_home(self) -> None:
        target = self.work_home.resolve()
        if self._home.resolve() not in target.parents:
            raise RuntimeError("the scenario home is outside the registry home")
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)


def _lab_pool() -> ProtocolLocalServerPool:
    # Imported here: the pool module imports ModelLocalServer from this one.
    from omnimarket.nodes.node_delegation_scenario_r2_effect.lab_local_pool import (
        LabLocalPool,
    )

    return LabLocalPool()


def _lab_lister() -> ModelLister:
    from omnimarket.nodes.node_delegation_scenario_r2_effect.lab_local_pool import (
        list_models,
    )

    return list_models


def _lab_load() -> LoadReader:
    from omnimarket.nodes.node_delegation_scenario_r2_effect.lab_local_pool import (
        read_waiting,
    )

    return read_waiting


def build_runner(
    env: Mapping[str, str] | None = None,
    *,
    trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
) -> HandlerScenarioR2:
    """The production wiring: the registry home, the bus commands and the scenario's settings from the environment."""
    environment = dict(os.environ if env is None else env)  # ONEX_FLAG_EXEMPT
    runtime = load_runtime()
    append_argv = shlex.split(environment.get(runtime.ledger_append_command_env, ""))
    if not append_argv:
        raise RuntimeError(
            f"{runtime.ledger_append_command_env} is not set; the result has no ledger route"
        )
    host = environment.get(runtime.host_env, "").strip() or socket.gethostname()
    home = Path(environment[runtime.home_env])
    return HandlerScenarioR2(
        runtime,
        home=home,
        environment=environment,
        runner=HandlerSubprocessCommand(environment),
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
        trigger=trigger,
        pool=_lab_pool(),
        lister=_lab_lister(),
        load=_lab_load(),
    )
