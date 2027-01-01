# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Bind the delivery reader's ports. Every read uses the requested lane."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import cast
from uuid import UUID, uuid4

from pydantic import ValidationError

from omnimarket.models.model_ticket_io import (
    EnumTicketOperation,
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.scm import ModelScmTerminal
from omnimarket.models.ticket_write_io import (
    ModelTicketWriteCompleted,
    ModelTicketWriteRequest,
)
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_lab_alarm.adapters.bus_adapters import (
    BusQueryCaller,
    ProtocolGatewayReader,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_rsd_delivery_evidence import (
    FLOOR_BARS,
    DeliveryProof,
    HandlerGatewayReadClient,
    HandlerPrStatePageSource,
    HandlerPrStateRead,
    HandlerRequiredContextsRead,
    ProjectionRead,
    bus_ticket_call,
    open_projection_client,
    read_over_bus,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelDeliveryBindRequest,
    ModelDeliveryBound,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryPorts,
    ProtocolDeliveryProof,
    ProtocolDeliveryRequired,
    ProtocolRedFacts,
    ProtocolStandingOrders,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_red_answer import (
    ProtocolRedAnswer,
)


@dataclass(frozen=True)
class DeliveryLedger:
    caller: BusQueryCaller

    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult:
        terminal = self.caller.ask(request, request.correlation_id)
        HandlerDeliveryPortsBind.check_terminal(
            terminal, request.correlation_id, "ledger_terminal_unread"
        )
        body = terminal.payload
        nested = body.get("result")
        if "query" not in body and isinstance(nested, dict):
            body = nested
        try:
            result = ModelWorkLedgerQueryResult.model_validate(body)
        except ValidationError as exc:
            raise EvidenceUnavailableError("ledger_reply_unread") from exc
        if (
            result.correlation_id != request.correlation_id
            or result.query != request.query
        ):
            raise EvidenceUnavailableError("ledger_reply_mismatch")
        return result


@dataclass(frozen=True)
class DeliveryTicket:
    call: Callable[[ModelTicketWriteRequest], ModelScmTerminal]
    lane: str

    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult:
        if request.operation is not EnumTicketOperation.READ or not request.ticket_id:
            raise EvidenceUnavailableError("ticket_not_read")
        command = ModelTicketWriteRequest(
            operation=EnumTicketOperation.READ,
            ticket_id=request.ticket_id,
            max_age_s=0,
            correlation_id=uuid4(),
            idempotency_key=uuid4().hex,
            requested_by_lane=self.lane,
        )
        terminal = self.call(command)
        HandlerDeliveryPortsBind.check_terminal(
            terminal, command.correlation_id, "ticket_terminal_unread"
        )
        try:
            answer = ModelTicketWriteCompleted.model_validate(terminal.payload)
        except ValidationError as exc:
            raise EvidenceUnavailableError("ticket_reply_unread") from exc
        if (
            answer.correlation_id != command.correlation_id
            or answer.operation != command.operation
            or answer.requested_by_lane != command.requested_by_lane
            or answer.requested_by_run != command.requested_by_run
            or answer.idempotency_key != command.idempotency_key
            or answer.replayed
            or answer.result.ticket_id != request.ticket_id
        ):
            raise EvidenceUnavailableError("ticket_reply_mismatch")
        return answer.result


@dataclass(frozen=True)
class DeliveryBus:
    gateway: ProtocolGatewayReader
    ledger: DeliveryLedger
    tracker: DeliveryTicket

    @classmethod
    def connect(
        cls, *, bus_lane: str, caller_lane: str, timeout_s: float
    ) -> DeliveryBus:
        if (
            not bus_lane.strip()
            or not caller_lane.strip()
            or not 0 < timeout_s < float("inf")
        ):
            raise EvidenceUnavailableError("delivery_route_unread")
        return cls(
            gateway=HandlerGatewayReadClient(
                route=partial(read_over_bus, lane=bus_lane, timeout_s=timeout_s)
            ),
            ledger=DeliveryLedger(BusQueryCaller(bus_lane, timeout_s)),
            tracker=DeliveryTicket(
                bus_ticket_call(bus_lane=bus_lane, timeout_s=timeout_s), caller_lane
            ),
        )


@dataclass(frozen=True)
class DeliveryPorts:
    """Use one request scope. The host owns the route, policy and evidence suppliers."""

    bus: DeliveryBus
    required_contexts: ProtocolDeliveryRequired
    red_facts: ProtocolRedFacts
    proof: ProtocolDeliveryProof
    now: Callable[[], datetime]
    ledger_window: timedelta
    max_pages: int
    required_names_max_age: timedelta
    draft_guard_steps: tuple[str, ...]
    pr_state_policy: ModelPrStateReadPolicy
    projection_url: str
    timeout_s: float
    red_answer: ProtocolRedAnswer | None = None
    standing_orders: ProtocolStandingOrders | None = None

    @property
    def gateway(self) -> ProtocolGatewayReader:
        return self.bus.gateway

    @property
    def ledger(self) -> DeliveryLedger:
        return self.bus.ledger

    @property
    def tracker(self) -> DeliveryTicket:
        return self.bus.tracker

    def project(self, repo: str, number: int) -> ModelPrStateRow:
        # ProjectionLandingSource.read returns aggregates with the head removed.
        # Use its raw page reader so the independent gateway comparison remains possible.
        if not self.projection_url.strip() or not 0 < self.timeout_s < float("inf"):
            raise EvidenceUnavailableError("projection_route_unread")
        with open_projection_client(self.projection_url) as client:
            return ProjectionRead(
                HandlerPrStatePageSource(client, timeout_seconds=self.timeout_s),
                HandlerPrStateRead(),
                self.pr_state_policy,
                self.now,
                max_pages=self.max_pages,
            ).read(repo, number)


class HandlerDeliveryPortsBind:
    """Register one request-scoped port set before the delivery reader is resolved."""

    async def handle(self, request: ModelDeliveryBindRequest) -> ModelDeliveryBound:
        ports = DeliveryPorts(
            bus=request.bus,
            required_contexts=HandlerRequiredContextsRead(request.required_source),
            red_facts=request.red_facts,
            red_answer=request.red_answer,
            standing_orders=request.standing_orders,
            proof=request.proof
            if request.proof is not None
            else DeliveryProof(
                request.bus.gateway,
                request.bus.ledger,
                request.now,
                request.max_pages,
                request.patch_ids,
            ),
            now=request.now,
            ledger_window=request.ledger_window,
            max_pages=request.max_pages,
            required_names_max_age=HandlerDeliveryPortsBind.required_names_policy()
            if request.required_names_max_age is None
            else request.required_names_max_age,
            draft_guard_steps=request.draft_guard_steps,
            pr_state_policy=request.pr_state_policy,
            projection_url=request.projection_url,
            timeout_s=request.timeout_s,
        )
        await request.container.service_registry.register_instance(
            cast("type", ProtocolDeliveryPorts), ports
        )
        return ModelDeliveryBound(ports=ports)

    @staticmethod
    def required_names_policy() -> timedelta:
        """Use the factory floor's freshness policy for this same branch audit projection."""
        return timedelta(minutes=FLOOR_BARS.required_contexts)

    @staticmethod
    def check_terminal(
        reply: ModelScmTerminal, correlation_id: UUID, failure: str
    ) -> None:
        if (
            not isinstance(reply, ModelScmTerminal)
            or reply.failed
            or reply.receipt.correlation_id != correlation_id
        ):
            raise EvidenceUnavailableError(failure)
