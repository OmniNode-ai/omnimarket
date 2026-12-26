# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Turn a computed admission answer into the decided event (OMN-21128).

No state, no file or network access and no decision of its own: it copies ids,
paths, digests, reason codes and receipts, and drops every violation detail. The
event id is the digest of the computed answer, so a redelivery of one answer is
the same admission event.
"""

from __future__ import annotations

import hashlib
import json

from omnimarket.models.exemplar_admission import (
    ModelExemplarAdmissionDecided,
    ModelExemplarAdmissionResult,
    ModelExemplarDecidedEntry,
)


class HandlerExemplarAdmissionOrchestrator:
    """Publish one decided event for one computed admission answer."""

    def handle(
        self, request: ModelExemplarAdmissionResult
    ) -> ModelExemplarAdmissionDecided:
        return ModelExemplarAdmissionDecided(
            admission_event_id=hashlib.sha256(
                json.dumps(
                    request.model_dump(mode="json"),
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest(),
            repository=request.repository,
            commit=request.commit,
            observed_at=request.observed_at,
            gate=request.gate,
            gate_version=request.gate_version,
            rules_version=request.rules_version,
            pure_import_list_version=request.pure_import_list_version,
            decisions=[
                ModelExemplarDecidedEntry(
                    node_id=decision.node_id,
                    node_archetype=decision.node_archetype,
                    contract_path=decision.contract_path,
                    handler_module=decision.handler_module,
                    content_sha256=decision.content_sha256,
                    admitted=decision.admitted,
                    reason_codes=[violation.code for violation in decision.violations],
                    receipt=decision.receipt,
                )
                for decision in request.decisions
            ],
        )
