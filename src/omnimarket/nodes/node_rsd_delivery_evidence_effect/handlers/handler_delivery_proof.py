# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compose the existing landing proof gate at the delivery reader's runtime boundary."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from omnimarket.models.model_proof_gate_reading import (
    ModelLedgerNotice,
    ModelProofGateRequest,
)
from omnimarket.nodes.node_landing_proof_gate_compute.adapters.policy import load_policy
from omnimarket.nodes.node_landing_proof_gate_compute.adapters.readers import (
    DeadlinePatchIdReader,
)
from omnimarket.nodes.node_landing_proof_gate_compute.protocols.protocol_proof_gate import (
    ProtocolPatchIdReader,
)
from omnimarket.nodes.node_landing_proof_gate_compute.runtime_landing_proof_gate import (
    DEFAULT_BUDGET_S,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_parts import (
    GatewayProofReader,
    HandlerLandingProofGate,
    HandlerProofNoticeRows,
    LedgerRowsReader,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_reads import (
    ProofRead,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelProofRunRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryGateway,
    ProtocolDeliveryLedger,
)


@dataclass(frozen=True)
class _Notices:
    reader: LedgerRowsReader

    def open_notices(
        self, repo: str, number: int
    ) -> tuple[ModelLedgerNotice, ...] | None:
        # Policy matches both the short name and its qualified OmniNode spelling.
        return self.reader.open_notices(repo.rsplit("/", 1)[-1], number)


@dataclass(frozen=True)
class _CheckedPatchIds:
    reader: ProtocolPatchIdReader | None

    def patch_id(self, repo: str, base: str, sha: str) -> str:
        value = (
            self.reader.patch_id(repo, base, sha) if self.reader is not None else None
        )
        if not value:
            # An unavailable comparison is not evidence of a different patch.
            raise EvidenceUnavailableError("proof_patch_id_unread")
        return value


class HandlerDeliveryProof:
    """Run the landing proof gate over one complete window of the ledger."""

    def handle(self, request: ModelProofRunRequest) -> ModelProofObservation:
        return self.read_proof(
            request.gateway,
            request.ledger,
            request.now,
            request.max_pages,
            request.patch_ids,
            request.repo,
            request.number,
            request.base,
            request.head,
        )

    @staticmethod
    def read_proof(
        gateway: ProtocolDeliveryGateway,
        ledger: ProtocolDeliveryLedger | None,
        now: Callable[[], datetime],
        max_pages: int,
        patch_ids: ProtocolPatchIdReader | None,
        repo: str,
        number: int,
        base: str,
        head: str,
    ) -> ModelProofObservation:
        if ledger is None:
            raise EvidenceUnavailableError("proof_ledger_unchecked")
        policy = load_policy()
        at = now()
        if at.utcoffset() is None:
            raise EvidenceUnavailableError("proof_clock_unread")
        until = at.astimezone(UTC)
        since = until.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(
            days=policy.ledger_days
        )
        rows = HandlerProofNoticeRows.notice_rows(
            ledger,
            since=since,
            until=until,
            max_pages=max_pages,
            correlation_id=uuid4(),
        )
        gate = HandlerLandingProofGate(
            policy,
            GatewayProofReader(gateway),
            _Notices(LedgerRowsReader(policy, rows, lambda: until)),
            _CheckedPatchIds(
                DeadlinePatchIdReader(patch_ids, DEFAULT_BUDGET_S)
                if patch_ids is not None
                else None
            ),
        )
        return ProofRead(ModelProofGateRequest, gate.handle).read(
            repo, number, base, head
        )


@dataclass(frozen=True)
class DeliveryProof:
    """The delivery reader's proof port, bound to one request scope."""

    gateway: ProtocolDeliveryGateway
    ledger: ProtocolDeliveryLedger | None
    now: Callable[[], datetime]
    max_pages: int
    patch_ids: ProtocolPatchIdReader | None = None

    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofObservation:
        return HandlerDeliveryProof.read_proof(
            self.gateway,
            self.ledger,
            self.now,
            self.max_pages,
            self.patch_ids,
            repo,
            number,
            base,
            head,
        )
