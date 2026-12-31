# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

from datetime import datetime, timedelta
from typing import Protocol

from omnimarket.models.model_github_gateway_io import (
    GithubGatewayResult,
    ModelGithubGatewayRequest,
)
from omnimarket.models.model_ticket_io import (
    ModelCreateTicketRequest,
    ModelCreateTicketResult,
)
from omnimarket.models.pr_state.model_pr_state_page_fetch import (
    ModelPrStatePageRequest,
    ModelPrStatePageResult,
)
from omnimarket.models.pr_state.model_pr_state_read_policy import ModelPrStateReadPolicy
from omnimarket.models.pr_state.model_pr_state_read_request import (
    ModelPrStateReadRequest,
)
from omnimarket.models.pr_state.model_pr_state_read_result import ModelPrStateReadResult
from omnimarket.models.pr_state.model_pr_state_row import ModelPrStateRow
from omnimarket.models.scm import ModelScmLocalReadRequest, ModelScmLocalReadResult
from omnimarket.models.work_ledger_query import (
    ModelWorkLedgerQueryRequest,
    ModelWorkLedgerQueryResult,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)


class ProtocolDeliveryGateway(Protocol):
    def read(self, request: ModelGithubGatewayRequest) -> GithubGatewayResult: ...


class ProtocolDeliveryLedger(Protocol):
    def handle(
        self, request: ModelWorkLedgerQueryRequest
    ) -> ModelWorkLedgerQueryResult: ...


class ProtocolDeliveryProof(Protocol):
    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofObservation: ...


class ProtocolDeliveryTicket(Protocol):
    def handle(self, request: ModelCreateTicketRequest) -> ModelCreateTicketResult: ...


class ProtocolProjectionJudge(Protocol):
    def handle(self, request: ModelPrStateReadRequest) -> ModelPrStateReadResult: ...


class ProtocolProjectionSource(Protocol):
    def handle(self, request: ModelPrStatePageRequest) -> ModelPrStatePageResult: ...


class ProtocolRedFacts(Protocol):
    def handle(self, request: ModelScmLocalReadRequest) -> ModelScmLocalReadResult: ...


class ProtocolDeliveryPorts(Protocol):
    """The host binds one set of read-only collaborators and the window policy."""

    def now(self) -> datetime: ...
    def project(self, repo: str, number: int) -> ModelPrStateRow: ...
    @property
    def gateway(self) -> ProtocolDeliveryGateway: ...
    @property
    def red_facts(self) -> ProtocolRedFacts: ...
    @property
    def proof(self) -> ProtocolDeliveryProof: ...
    @property
    def ledger(self) -> ProtocolDeliveryLedger: ...
    @property
    def tracker(self) -> ProtocolDeliveryTicket: ...
    @property
    def ledger_window(self) -> timedelta: ...
    @property
    def max_pages(self) -> int: ...
    @property
    def pr_state_policy(self) -> ModelPrStateReadPolicy: ...
    @property
    def draft_guard_steps(self) -> tuple[str, ...]: ...
