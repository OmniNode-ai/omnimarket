# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run one delegation check (C13, C14 or C17) once and put the run on the bus (OMN-26043).

``handle(request) -> result`` sends the check's task through the delegation responder chain the settings store declares
(local least busy, then OpenRouter, then the Claude API; no check names one model), grades what the customer machine
observed, builds the run record (``ModelMvpRun``-shaped, so the beta board reads the check from the bus) and publishes it on
the overlay's result topic. A task that never reached a local responder reads NOT_MEASURED with the chain it tried; a
collector the machine lacks reads PRECONDITION-ABSENT; a probe that raises is an ERROR run. None is green, and every one is
still emitted: a broken probe must read red, never silent.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable, Collection, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

import yaml

from omnimarket.handlers.routing.delegation_check_responder_chain import (
    ModelChainResolution,
    resolve_chain,
)
from omnimarket.models.overlay_documents.model_delegation_check_probe_overlay import (
    ModelFallThroughSettings,
)
from omnimarket.models.overlay_documents.model_delegation_check_responders_overlay import (
    ModelDelegationCheckResponder,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.gateway_checks import (
    CUSTOMER_LOCAL_CHECKS,
    GATEWAY_ONLY_CHECKS,
    GatewayRunSettings,
    run_gateway_check,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.grade_dashboard_session import (
    grade_c30_dashboard,
)
from omnimarket.nodes.node_delegation_check_probe_effect.handlers.grade_delegation_checks import (
    grade_c13,
    grade_c14,
    grade_c17,
    grade_chain_tier_order,
    grade_fall_through,
    grade_ladder_backends,
)
from omnimarket.nodes.node_delegation_check_probe_effect.models.model_delegation_check_probe import (
    CAUSE_PRODUCT,
    CheckId,
    EnumCheckVerdict,
    ModelChainSource,
    ModelCheckClause,
    ModelCheckPrecondition,
    ModelDelegationCheckReading,
    ModelDelegationCheckRequest,
    ModelDelegationCheckResult,
)
from omnimarket.nodes.node_delegation_check_probe_effect.protocols.protocol_delegation_check import (
    CollectorAbsentError,
    ProtocolCheckResultPublisher,
    ProtocolCustomerMachine,
    ProtocolDashboardMachine,
    ProtocolFallThroughMachine,
    ProtocolGatewayClient,
    ProtocolResponderReader,
)

NODE = "node_delegation_check_probe_effect"
EVENT_TYPE = "delegation_check.probe.completed"


def contract_topics() -> tuple[str, ...]:
    contract = yaml.safe_load(
        (Path(__file__).parent.parent / "contract.yaml").read_text(encoding="utf-8")
    )
    return tuple(str(t) for t in contract["event_bus"]["publish_topics"])


def contract_fall_through() -> ModelFallThroughSettings | None:
    """The fall-through setting the node's contract declares (OMN-26043); None when the contract declares none."""
    contract = yaml.safe_load(
        (Path(__file__).parent.parent / "contract.yaml").read_text(encoding="utf-8")
    )
    declared = contract.get("fall_through")
    return (
        None if declared is None else ModelFallThroughSettings.model_validate(declared)
    )


def _new_run_id(check_id: str, now: datetime) -> str:
    return f"{check_id.lower()}-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"


#: Checks that run a delegation through the responder chain: the serving tier must be the chain's pick (OMN-26043).
CHAIN_ROUTED_CHECKS: Final[frozenset[str]] = frozenset(
    {"C13", "C14", "C15", "C16", "C28", "C30"}
)
#: Checks that run under the tenant's own key: only the provider the tenant chose may answer.
OWN_KEY_CHECKS: Final[frozenset[str]] = frozenset({"C29"})


class HandlerDelegationCheckProbe:
    def __init__(
        self,
        *,
        responders: Sequence[ModelDelegationCheckResponder] | None,
        reader: ProtocolResponderReader,
        machine: ProtocolCustomerMachine,
        publisher: ProtocolCheckResultPublisher,
        topic: str,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        run_id_factory: Callable[[str, datetime], str] = _new_run_id,
        gateway: ProtocolGatewayClient | None = None,
        chain_gateway: ProtocolGatewayClient | None = None,
        gateway_refusal: ModelCheckPrecondition | None = None,
        gateway_settings: GatewayRunSettings | None = None,
        chain_source: ModelChainSource | None = None,
        fall_through_checks: Collection[CheckId] = (),
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._responders = None if responders is None else tuple(responders)
        self._reader = reader
        self._machine = machine
        self._publisher = publisher
        self._topic = topic
        self._clock = clock
        self._run_id = run_id_factory
        self._gateway = gateway
        # The keyless tenant's client: the chain-routed checks act through it, so the gateway walks the chain for them.
        self._chain_gateway = chain_gateway
        # A precondition the tick found absent before any check ran (the gateway refuses the declared tenant key, OMN-27898).
        self._gateway_refusal = gateway_refusal
        self._gateway_settings = gateway_settings or GatewayRunSettings()
        self._chain_source = chain_source
        # The checks the overlay's declared fall_through setting turns the leg on for; none by default.
        self._fall_through_checks = frozenset(fall_through_checks)
        self._sleep = sleep
        self._monotonic = monotonic

    def _absent_reading(self, name: str, detail: str) -> ModelDelegationCheckReading:
        assert self._gateway is not None
        return ModelDelegationCheckReading(
            endpoint=self._gateway.gateway_url,
            tenant_slug=self._gateway.tenant_slug,
            preconditions=(
                ModelCheckPrecondition(name=name, present=False, detail=detail),
            ),
        )

    def _gateway_check(
        self, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckReading:
        """A gateway check with the responder chain read first: every check's record carries the live catalog (OMN-26628)."""
        if self._responders is None:
            return self._gateway_grade(request, None)
        resolution = resolve_chain(self._responders, self._reader.read)
        return self._gateway_grade(request, resolution).model_copy(
            update=self._chain_head(resolution)
        )

    def _gateway_grade(
        self,
        request: ModelDelegationCheckRequest,
        resolution: ModelChainResolution | None,
    ) -> ModelDelegationCheckReading:
        """A check a cloud workflow used to grade: graded by requests to the settings store's gateway, and only to it."""
        if self._gateway_refusal is not None:
            return ModelDelegationCheckReading(preconditions=(self._gateway_refusal,))
        if self._gateway is None:
            return ModelDelegationCheckReading(
                preconditions=(
                    ModelCheckPrecondition(
                        name="gateway_row",
                        present=False,
                        detail="the settings store serves no delegation_check_gateway row, so no gateway address is known",
                    ),
                )
            )
        client = self._gateway
        if resolution is None:
            return self._absent_reading(
                "responders_row",
                "the settings store serves no delegation_check_responders row, so no responder chain is known",
            )
        chain_tier: str | None = None
        ladder: tuple[ModelCheckClause, ...] = ()
        own_key_provider: str | None = None
        if request.check_id in CHAIN_ROUTED_CHECKS:
            chain_tier = resolution.tier
            ladder = grade_ladder_backends(resolution.attempts)
            if self._chain_gateway is not None:
                client = self._chain_gateway
        elif request.check_id in OWN_KEY_CHECKS:
            own_key_provider = self._gateway.chosen_provider
            if own_key_provider is None:
                return self._absent_reading(
                    "chosen_provider",
                    "the delegation_check_gateway row names no chosen_provider, so which provider the tenant's own key must reach is unknown",
                )
        try:
            reading = run_gateway_check(
                request.check_id,
                client,
                self._gateway_settings,
                sleep=self._sleep,
                monotonic=self._monotonic,
                chain_tier=chain_tier,
                own_key_provider=own_key_provider,
            )
            if ladder and reading.not_measured is None:
                reading = reading.model_copy(
                    update={"clauses": (*reading.clauses, *ladder)}
                )
            return reading
        except CollectorAbsentError as exc:
            # The row was read; the run keeps the address and the tenant beside the credential that is absent.
            return ModelDelegationCheckReading(
                endpoint=self._gateway.gateway_url,
                tenant_slug=self._gateway.tenant_slug,
                preconditions=(
                    ModelCheckPrecondition(
                        name=exc.name, present=False, detail=exc.detail
                    ),
                ),
            )

    @staticmethod
    def _chain_head(resolution: ModelChainResolution) -> dict[str, object]:
        return {
            "chain": resolution.attempts,
            "chosen_tier": resolution.tier,
            "chosen_responder": resolution.base_url,
            "served_model": resolution.served_model,
            "window": resolution.window,
            "capabilities": resolution.capabilities,
            "input_usd_per_million": resolution.input_usd_per_million,
            "output_usd_per_million": resolution.output_usd_per_million,
        }

    def _task_check(
        self, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckReading:
        if self._responders is None:
            return ModelDelegationCheckReading(
                preconditions=(
                    ModelCheckPrecondition(
                        name="responders_row",
                        present=False,
                        detail="the settings store serves no delegation_check_responders row, so no responder chain is known",
                    ),
                )
            )
        resolution = resolve_chain(self._responders, self._reader.read)
        head = self._chain_head(resolution)
        if not resolution.is_local or not resolution.base_url:
            tried = ", ".join(
                f"{a.base_url or a.tier}:{a.outcome}" for a in resolution.attempts
            )
            return ModelDelegationCheckReading(
                **head,
                not_measured=f"no local responder served a model with a window; the chain advanced to {resolution.tier} ({tried})",
            )
        assert resolution.served_model is not None
        try:
            observation = self._machine.run_delegation(request.check_id, resolution)
            if request.check_id == "C13":
                clauses = grade_c13(
                    observation,
                    responder_base=resolution.base_url,
                    served_model=resolution.served_model,
                )
            else:
                clauses = grade_c14(
                    observation, self._machine.collect_routing(resolution)
                )
        except CollectorAbsentError as exc:
            # The chain was read live; the run keeps it beside the absent collector.
            return ModelDelegationCheckReading(
                **head,
                preconditions=(
                    ModelCheckPrecondition(
                        name=exc.name, present=False, detail=exc.detail
                    ),
                ),
            )
        return ModelDelegationCheckReading(**head, clauses=clauses)

    def _fall_through_leg(
        self, reading: ModelDelegationCheckReading, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckReading:
        """C13 and C14: one task with the local rung unusable for the run, and the chain's declared fall-through read."""
        if self._responders is None:
            return reading
        if not isinstance(self._machine, ProtocolFallThroughMachine):
            # The leg is the machine's to offer: a machine without the collector keeps its reading as it was, and no clause
            # of the leg is claimed (the clean-install machine gains the collector with the declared CLI override).
            return reading
        resolution = resolve_chain(
            self._responders, self._reader.read, local_unusable=True
        )
        try:
            observation = self._machine.run_fall_through(request.check_id, resolution)
        except CollectorAbsentError as exc:
            absent = ModelCheckPrecondition(
                name=exc.name, present=False, detail=exc.detail
            )
            return reading.model_copy(
                update={"preconditions": (*reading.preconditions, absent)}
            )
        return reading.model_copy(
            update={
                "clauses": (
                    *reading.clauses,
                    *grade_fall_through(observation, resolution),
                ),
                "fall_through_attempts": resolution.attempts,
            }
        )

    def _surface_check(self) -> ModelDelegationCheckReading:
        # The surface check grades no model, so a chain that left the local tier never turns it red; it still runs through
        # the chain and records it, so every check's record names the responder the lab served when it ran.
        head: dict[str, object] = (
            {}
            if self._responders is None
            else self._chain_head(resolve_chain(self._responders, self._reader.read))
        )
        try:
            observation = self._machine.collect_surface()
        except CollectorAbsentError as exc:
            # The chain was read live; the run keeps it beside the absent collector.
            return ModelDelegationCheckReading(
                **head,
                preconditions=(
                    ModelCheckPrecondition(
                        name=exc.name, present=False, detail=exc.detail
                    ),
                ),
            )
        # An install that did not complete installed no core to read: that is the install clause failing, which must read FAIL
        # (the product's own line did not install), never an absent instrument.
        installed = observation.install_rc == 0 and observation.install_linked_onex
        precondition = ModelCheckPrecondition(
            name="operator_switch_named",
            present=observation.operator_switch_env is not None or not installed,
            detail="the installed core names the switch that shows every command group"
            if observation.operator_switch_env
            else "the installed core was not read for its operator switch"
            if installed
            else "the guide's install line did not complete, so no core was installed to read",
        )
        return ModelDelegationCheckReading(
            **head, clauses=grade_c17(observation), preconditions=(precondition,)
        )

    def _chain_order_leg(
        self, reading: ModelDelegationCheckReading
    ) -> ModelDelegationCheckReading:
        """C15: the chain it was handed is asserted in tier order beside the gateway run."""
        if self._responders is None:
            absent = ModelCheckPrecondition(
                name="responders_row",
                present=False,
                detail="the settings store serves no delegation_check_responders row, so the chain's tier order is unread",
            )
            return reading.model_copy(
                update={"preconditions": (*reading.preconditions, absent)}
            )
        return reading.model_copy(
            update={
                "clauses": (
                    *reading.clauses,
                    grade_chain_tier_order(self._responders),
                )
            }
        )

    def _dashboard_leg(
        self, reading: ModelDelegationCheckReading
    ) -> ModelDelegationCheckReading:
        """C30 on a machine with a dashboard collector: the customer path's clauses join the gateway reading's."""
        if not isinstance(self._machine, ProtocolDashboardMachine):
            return reading
        if self._responders is None:
            absent: tuple[ModelCheckPrecondition, ...] = (
                ModelCheckPrecondition(
                    name="responders_row",
                    present=False,
                    detail="the settings store serves no delegation_check_responders row, so the dashboard run has no model to delegate to",
                ),
            )
            return reading.model_copy(
                update={"preconditions": (*reading.preconditions, *absent)}
            )
        resolution = resolve_chain(self._responders, self._reader.read)
        if not resolution.is_local or not resolution.base_url:
            return reading.model_copy(
                update={
                    "not_measured": reading.not_measured
                    or f"no local responder served a model with a window; the dashboard run was not made ({resolution.tier})"
                }
            )
        try:
            clauses, preconditions = grade_c30_dashboard(
                self._machine.collect_dashboard(resolution)
            )
        except CollectorAbsentError as exc:
            clauses = ()
            preconditions = (
                ModelCheckPrecondition(name=exc.name, present=False, detail=exc.detail),
            )
        return reading.model_copy(
            update={
                "clauses": (*reading.clauses, *clauses),
                "preconditions": (*reading.preconditions, *preconditions),
            }
        )

    def _with_gateway_leg(
        self, reading: ModelDelegationCheckReading, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckReading:
        """A customer-local check is also read from the gateway: its clauses and absent surfaces join the machine reading's."""
        assert request.check_id in CUSTOMER_LOCAL_CHECKS
        leg = self._gateway_check(request)
        return reading.model_copy(
            update={
                "clauses": (*reading.clauses, *leg.clauses),
                "preconditions": (*reading.preconditions, *leg.preconditions),
                "not_measured": reading.not_measured or leg.not_measured,
                # A machine reading that was not measured keeps its own cause; else the gateway leg's.
                "not_measured_cause": reading.not_measured_cause
                if reading.not_measured
                else leg.not_measured_cause,
                "endpoint": leg.endpoint,
                "tenant_slug": leg.tenant_slug,
            }
        )

    def _reading(
        self, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckReading:
        if request.check_id in GATEWAY_ONLY_CHECKS:
            reading = self._gateway_check(request)
            if request.check_id == "C15":
                reading = self._chain_order_leg(reading)
            if request.check_id == "C30":
                reading = self._dashboard_leg(reading)
        else:
            try:
                reading = (
                    self._surface_check()
                    if request.check_id == "C17"
                    else self._task_check(request)
                )
            except CollectorAbsentError as exc:
                reading = ModelDelegationCheckReading(
                    preconditions=(
                        ModelCheckPrecondition(
                            name=exc.name, present=False, detail=exc.detail
                        ),
                    )
                )
            if request.check_id in self._fall_through_checks:
                reading = self._fall_through_leg(reading, request)
            reading = self._with_gateway_leg(reading, request)
        return reading.model_copy(update={"versions": self._machine.versions()})

    def handle(
        self, request: ModelDelegationCheckRequest
    ) -> ModelDelegationCheckResult:
        created = self._clock()
        error: str | None = None
        try:
            reading = self._reading(request)
        except CollectorAbsentError as exc:
            reading = ModelDelegationCheckReading(
                preconditions=(
                    ModelCheckPrecondition(
                        name=exc.name, present=False, detail=exc.detail
                    ),
                )
            )
        except Exception as exc:  # the run is recorded as an ERROR, never lost
            reading = ModelDelegationCheckReading()
            error = f"{type(exc).__name__}: {exc}"[-2000:]
        verdict = EnumCheckVerdict.ERROR if error else reading.verdict()
        if verdict is EnumCheckVerdict.ERROR and error is None:
            error = "no clause was graded and nothing was absent"
        cause = {
            EnumCheckVerdict.FAIL: CAUSE_PRODUCT,
            EnumCheckVerdict.NOT_MEASURED: reading.not_measured_cause,
        }.get(verdict)
        result = ModelDelegationCheckResult(
            correlation_id=request.correlation_id,
            check_id=request.check_id,
            run_id=self._run_id(request.check_id, created),
            created_at=created,
            finished_at=self._clock(),
            event=request.trigger,
            status="errored" if verdict is EnumCheckVerdict.ERROR else "completed",
            conclusion="success" if verdict is EnumCheckVerdict.PASS else "failure",
            verdict=verdict,
            cause_class=cause,
            clauses=reading.clauses,
            preconditions=reading.preconditions,
            chain=reading.chain,
            fall_through_attempts=reading.fall_through_attempts,
            chosen_tier=reading.chosen_tier,
            chosen_responder=reading.chosen_responder,
            served_model=reading.served_model,
            window=reading.window,
            capabilities=reading.capabilities,
            input_usd_per_million=reading.input_usd_per_million,
            output_usd_per_million=reading.output_usd_per_million,
            versions=reading.versions,
            gateway_url=reading.endpoint,
            tenant_slug=reading.tenant_slug,
            served_by=reading.served_by,
            build_sha=reading.build_sha,
            graded_runs=reading.graded_runs,
            chain_source=self._chain_source,
            error=error
            or (
                reading.not_measured
                if verdict is EnumCheckVerdict.NOT_MEASURED
                else None
            ),
        )
        accepted = self._publisher.publish(
            topic=self._topic,
            event_type=EVENT_TYPE,
            payload={
                **result.model_dump(mode="json", exclude={"emitted"}),
                "criterion": request.check_id,
                "mvp_run": result.mvp_run(),
            },
            event_id=result.run_id,
            correlation_id=request.correlation_id,
            partition_key=request.check_id,
        )
        return result.model_copy(update={"emitted": accepted})


__all__ = [
    "EVENT_TYPE",
    "NODE",
    "HandlerDelegationCheckProbe",
    "ModelChainResolution",
    "contract_topics",
]
