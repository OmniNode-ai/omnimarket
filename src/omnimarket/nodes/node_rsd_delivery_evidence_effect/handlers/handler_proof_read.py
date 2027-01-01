# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the landing proof gate and refuse an answer it cannot stand behind."""

import re
from collections.abc import Callable
from dataclasses import dataclass

from pydantic import BaseModel

from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelProofReadRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_proof_observation import (
    ModelProofObservation,
)


class HandlerProofRead:
    """Refuse an answer of the proof gate that it cannot stand behind."""

    def handle(self, request: ModelProofReadRequest) -> ModelProofObservation:
        return self.read_proof(
            request.request_type,
            request.gate,
            request.repo,
            request.number,
            request.base,
            request.head,
        )

    @staticmethod
    def read_proof[Request: BaseModel](
        request_type: type[Request],
        gate: Callable[[Request], BaseModel],
        repo: str,
        number: int,
        base: str,
        head: str,
    ) -> ModelProofObservation:
        if not base.strip() or not re.fullmatch(r"[a-f0-9]{40}", head):
            raise EvidenceUnavailableError("incomplete_proof_subject")
        subject = {
            "repo": repo,
            "number": number,
            "base": base,
            "head": head,
            "check_ledger": True,
        }
        request = request_type.model_validate(subject, strict=True)
        if request.model_dump(include=set(subject)) != subject:
            raise EvidenceUnavailableError("proof_request_mismatch")
        reply = ModelProofObservation.model_validate(gate(request))
        if not reply.ledger_checked or any(
            r.code == "proof_unreadable" for r in reply.reasons
        ):
            raise EvidenceUnavailableError("proof_unreadable")
        if (reply.answer == "PROVEN") == bool(reply.reasons):
            raise EvidenceUnavailableError("proof_inconsistent")
        if reply.answer == "PROVEN" and not (reply.proof or reply.exempt):
            raise EvidenceUnavailableError("proof_missing_basis")
        return reply


@dataclass(frozen=True)
class ProofRead[Request: BaseModel]:
    """Inject ModelProofGateRequest and the bound HandlerLandingProofGate.handle."""

    request_type: type[Request]
    gate: Callable[[Request], BaseModel]

    def read(
        self, repo: str, number: int, base: str, head: str
    ) -> ModelProofObservation:
        return HandlerProofRead.read_proof(
            self.request_type, self.gate, repo, number, base, head
        )
