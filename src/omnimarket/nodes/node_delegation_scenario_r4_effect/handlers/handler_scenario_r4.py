# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
# unimported-handler-allow: HandlerScenarioR4 is built by the node CLI factory (build_runner) with the contract runtime block, not routed by handler_routing or imported by name
"""Scenario R4, every rung fails and time is shared fairly (OMN-23173, readiness plan 2.2).

One run drives the delegation skill handler with synthetic requests and rungs-mode probe ladders:

1. a rung stopped (nothing listening), a rung killed mid-call and a rung slowed past its deadline, each followed by a healthy
   rung: the run completes, walks both rungs, types the failed attempt (a killed rung is not ``unknown``, OMN-21313), ends
   inside the class ceiling, and the returned bytes carry the fixed answer;
2. a ladder with every rung down: the run ends ``failed``, cause ``returned_to_caller``, a reason from the closed list
   (OMN-23165) and ``savings_usd`` 0;
3. a slowed rung, then a rung that declares its credential absent -- never attempted, no provider call, the same skip
   production takes (OMN-23511) -- then a healthy one: the run completes, the absent rung is never walked, the slowed rung is
   typed and the healthy rung answers.

Every assertion compares typed fields or bytes of the terminal; no model judges a pass. The result goes to the ledger first (one
STATUS row, the row the green-days reading counts) and then to the bus.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.enums.enum_probe_rung_credential import EnumProbeRungCredential
from omnimarket.handlers.delegation_readiness_probe import (
    LegTransportScope,
    ModelLegOutcome,
    ModelLegSpec,
    ModelRungScript,
    ProtocolLegTransport,
    run_leg,
)
from omnimarket.handlers.delegation_readiness_scenario import (
    ModelReadinessRuntime,
    ReadinessScenarioBase,
    build_scenario,
    read_contract,
)
from omnimarket.handlers.delegation_readiness_scenario import (
    load_schedule as load_schedule_from,
)
from omnimarket.handlers.delegation_scenario_runtime import (
    LedgerAppender,
    ModelScenarioSchedule,
    ProtocolScenarioEventSink,
)
from omnimarket.models.model_delegation_scenario import (
    EnumScenarioTrigger,
    ModelScenarioResult,
)

NODE_DIR = Path(__file__).resolve().parents[1]
CONTRACT_PATH = NODE_DIR / "contract.yaml"
NODE_NAME = "node_delegation_scenario_r4_effect"
NODE_MODULE = f"omnimarket.nodes.{NODE_NAME}"
PROBE_SCENARIO_PROMPT_TASK = "research"

Clock = Callable[[], datetime]


class ModelScenarioR4RunCommand(BaseModel):
    """One run of scenario R4. It carries no value: every setting is in the node's contract and inputs file."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class ModelRecoverLeg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    #: The typed failure class the first (failed) rung's attempt must carry.
    expect_failure_class: str = Field(min_length=1)
    rungs: tuple[ModelRungScript, ...] = Field(min_length=2)


class ModelAllDownLeg(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    rungs: tuple[ModelRungScript, ...] = Field(min_length=2)


class ModelCredentialAbsentLeg(BaseModel):
    """A leg whose absent rungs the port must skip, never attempt (OMN-23511)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    #: The typed failure class the first (failed) rung's attempt must carry.
    expect_failure_class: str = Field(min_length=1)
    rungs: tuple[ModelRungScript, ...] = Field(min_length=3)

    @model_validator(mode="after")
    def validate_absent_rung(self) -> Self:
        """At least one absent rung, and never the last: the leg must end on a rung that can answer."""
        if not self.absent_backend_ids:
            raise ValueError("the leg needs a rung with credential declared_absent")
        if self.rungs[-1].backend_id in self.absent_backend_ids:
            raise ValueError(
                f"the last rung must be attemptable, {self.rungs[-1].backend_id!r} declares no credential"
            )
        return self

    @property
    def absent_backend_ids(self) -> tuple[str, ...]:
        """The backend ids of the rungs this leg expects never to be attempted."""
        return tuple(
            rung.backend_id
            for rung in self.rungs
            if rung.credential is EnumProbeRungCredential.DECLARED_ABSENT
        )


class ModelR4Inputs(BaseModel):
    """The committed ladder file of scenario R4."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    class_ceiling_ms: int = Field(ge=1)
    answer_marker: str = Field(min_length=8)
    answer: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    end_of_ladder_reasons: tuple[str, ...] = Field(min_length=1)
    recover_legs: tuple[ModelRecoverLeg, ...] = Field(min_length=3)
    all_down_leg: ModelAllDownLeg
    credential_absent_leg: ModelCredentialAbsentLeg

    def leg_spec(self, name: str, rungs: tuple[ModelRungScript, ...]) -> ModelLegSpec:
        return ModelLegSpec(
            name=name,
            task_type=PROBE_SCENARIO_PROMPT_TASK,
            prompt=self.prompt,
            answer=self.answer,
            rungs=rungs,
        )


def load_inputs(path: Path) -> ModelR4Inputs:
    return ModelR4Inputs.model_validate(
        yaml.safe_load(path.read_text(encoding="utf-8"))
    )


def load_runtime(path: Path = CONTRACT_PATH) -> ModelReadinessRuntime:
    return ModelReadinessRuntime.model_validate(read_contract(path)["runtime"])


def load_schedule(path: Path = CONTRACT_PATH) -> ModelScenarioSchedule:
    return load_schedule_from(path)


class HandlerScenarioR4(ReadinessScenarioBase):
    """Run scenario R4 once, write its STATUS row and emit its result on the bus."""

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
        inputs_path: Path | None = None,
    ) -> None:
        super().__init__(
            runtime,
            home=home,
            environment=environment,
            appender=appender,
            sink=sink,
            terminal_topic=terminal_topic,
            transport_factory=transport_factory,
            trigger=trigger,
            clock=clock,
        )
        self._inputs_path = inputs_path or NODE_DIR / runtime.inputs_relpath

    def handle(self, request: ModelScenarioR4RunCommand) -> ModelScenarioResult:
        return self.run()

    # -- the scenario ---------------------------------------------------------------------------------------------

    def _run_leg(self, spec: ModelLegSpec) -> ModelLegOutcome:
        with LegTransportScope(self._transport_factory()) as transport:
            return run_leg(
                spec,
                transport,
                work_dir=self.work_dir,
                tenant_slug=self._runtime.probe_tenant_slug,
            )

    def _scenario(self, assertions: list[str]) -> str:
        problems: list[str] = []

        def check(name: str, held: bool, why: str = "") -> None:
            assertions.append(("+" if held else "-") + name)
            if not held and why:
                problems.append(f"{name}: {why}")

        try:
            inputs = load_inputs(self._inputs_path)
        except (OSError, ValueError) as exc:
            assertions.append("-inputs_readable")
            return f"inputs unreadable: {type(exc).__name__}"
        assertions.append("+inputs_readable")
        marker = inputs.answer_marker

        for leg in inputs.recover_legs:
            outcome = self._run_leg(inputs.leg_spec(leg.name, leg.rungs))
            healthy = leg.rungs[-1].backend_id
            first = outcome.attempts[0] if outcome.attempts else None
            check(
                f"{leg.name}_completed",
                outcome.status == "completed",
                f"status {outcome.status}, cause {outcome.terminal_failure_cause}",
            )
            check(
                f"{leg.name}_walked_both",
                outcome.walked == tuple(rung.backend_id for rung in leg.rungs),
                f"walked {outcome.walked}",
            )
            check(
                f"{leg.name}_typed",
                first is not None
                and first.failure_class == leg.expect_failure_class
                and first.failure_class != "unknown",
                f"first attempt failure_class {first.failure_class if first else None}, want {leg.expect_failure_class}",
            )
            check(
                f"{leg.name}_healthy_accepted",
                bool(outcome.attempts)
                and outcome.attempts[-1].backend_id == healthy
                and outcome.attempts[-1].accepted,
                _healthy_not_accepted(outcome, healthy),
            )
            check(
                f"{leg.name}_inside_ceiling",
                0 < outcome.execution_duration_ms <= inputs.class_ceiling_ms,
                f"{outcome.execution_duration_ms} ms against a {inputs.class_ceiling_ms} ms ceiling",
            )
            check(
                f"{leg.name}_answer_bytes",
                marker in outcome.final_answer,
                "the returned bytes do not carry the fixed answer",
            )

        down = inputs.all_down_leg
        ended = self._run_leg(inputs.leg_spec(down.name, down.rungs))
        check("every_down_failed", ended.status == "failed", f"status {ended.status}")
        check(
            "every_down_returned_to_caller",
            ended.terminal_failure_cause == "returned_to_caller",
            f"cause {ended.terminal_failure_cause}",
        )
        check(
            "every_down_reason_in_closed_list",
            ended.terminal_failure_reason in inputs.end_of_ladder_reasons,
            f"reason {ended.terminal_failure_reason}",
        )
        check(
            "every_down_savings_zero",
            ended.cost_savings_usd == 0.0,
            f"savings {ended.cost_savings_usd}",
        )
        check(
            "every_down_typed",
            bool(ended.attempts)
            and all(a.failure_class not in (None, "unknown") for a in ended.attempts),
            f"attempt classes {[a.failure_class for a in ended.attempts]}",
        )

        absent = inputs.credential_absent_leg
        walked_expected = tuple(
            rung.backend_id
            for rung in absent.rungs
            if rung.backend_id not in absent.absent_backend_ids
        )
        skipped = self._run_leg(inputs.leg_spec(absent.name, absent.rungs))
        first_attempt = skipped.attempts[0] if skipped.attempts else None
        last_attempt = skipped.attempts[-1] if skipped.attempts else None
        absent_leg_problems = [
            reason
            for held, reason in (
                (skipped.status == "completed", f"status {skipped.status}"),
                (
                    not set(absent.absent_backend_ids) & set(skipped.walked),
                    f"an absent rung was attempted, walked {skipped.walked}",
                ),
                (
                    skipped.walked == walked_expected,
                    f"walked {skipped.walked}, want {walked_expected}",
                ),
                (
                    first_attempt is not None
                    and first_attempt.failure_class == absent.expect_failure_class
                    and first_attempt.failure_class != "unknown",
                    f"first attempt failure_class {first_attempt.failure_class if first_attempt else None}, "
                    f"want {absent.expect_failure_class}",
                ),
                (
                    last_attempt is not None
                    and last_attempt.accepted
                    and last_attempt.backend_id == absent.rungs[-1].backend_id,
                    "the last rung was not the accepted attempt",
                ),
                (
                    marker in skipped.final_answer,
                    "the returned bytes do not carry the fixed answer",
                ),
            )
            if not held
        ]
        check(
            "credential_absent_leg",
            not absent_leg_problems,
            "; ".join(absent_leg_problems),
        )
        return "; ".join(problems) or "every assertion held"


def _healthy_not_accepted(outcome: ModelLegOutcome, healthy: str) -> str:
    """Name the rung that failed with its cause and HTTP status, so a red row says which attempt broke."""
    failed = [a for a in outcome.attempts if a.backend_id == healthy and not a.accepted]
    if not failed:
        return f"the healthy rung {healthy} was not the accepted attempt"
    last = failed[-1]
    return (
        f"the healthy rung {healthy} was not the accepted attempt: "
        f"{last.failure_class} HTTP {last.http_status}"
    )


def build_runner(
    env: Mapping[str, str] | None = None,
    *,
    trigger: EnumScenarioTrigger = EnumScenarioTrigger.SCHEDULE,
) -> HandlerScenarioR4:
    """The production wiring: the registry home, the bus commands and the contract's leg backend."""
    runtime = load_runtime()
    built = build_scenario(
        HandlerScenarioR4,
        runtime,
        contract_path=CONTRACT_PATH,
        env=os.environ if env is None else env,  # ONEX_FLAG_EXEMPT
        trigger=trigger,
    )
    assert isinstance(built, HandlerScenarioR4)
    return built
