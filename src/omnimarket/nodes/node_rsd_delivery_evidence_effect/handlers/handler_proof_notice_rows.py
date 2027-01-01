# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read a complete ledger window before the landing gate resolves releases."""

from datetime import datetime
from uuid import UUID

from omnimarket.models.model_proof_gate_reading import (
    NOTICE_TYPES,
    ROW_RE,
)
from omnimarket.models.work_ledger_query import ModelWorkLedgerRowRecord
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_reads import (
    HandlerLedgerWindow,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_delivery_parts import (
    ModelLedgerWindow,
    ModelProofNoticeRequest,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.models.model_evidence_unavailable import (
    EvidenceUnavailableError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.protocols.protocol_delivery_ports import (
    ProtocolDeliveryLedger,
)


class HandlerProofNoticeRows:
    """The rows that can hold or release a notice."""

    KINDS = tuple(sorted(NOTICE_TYPES | {"RELEASE"}))

    def handle(self, request: ModelProofNoticeRequest) -> ModelLedgerWindow:
        return ModelLedgerWindow(
            rows=self.notice_rows(
                request.ledger,
                since=request.since,
                until=request.until,
                max_pages=request.max_pages,
                correlation_id=request.correlation_id,
            )
        )

    @staticmethod
    def notice_rows(
        ledger: ProtocolDeliveryLedger,
        *,
        since: datetime,
        until: datetime,
        max_pages: int,
        correlation_id: UUID,
    ) -> tuple[ModelWorkLedgerRowRecord, ...]:
        """A release may name only a hold ID. Never narrow this query by PR or ticket."""
        rows = HandlerLedgerWindow.read_rows(
            ledger,
            since=since,
            until=until,
            max_pages=max_pages,
            correlation_id=correlation_id,
            kinds=HandlerProofNoticeRows.KINDS,
        )
        for row in rows:
            match = ROW_RE.fullmatch(row.text)
            if (
                row.row_type not in HandlerProofNoticeRows.KINDS
                or row.row_ts.utcoffset() is None
                or not since <= row.row_ts <= until
                or not match
                or match[2] != row.row_type
                or row.raw_row.partition("\n")[0] != row.text
            ):
                raise EvidenceUnavailableError("ledger_notice_mismatch")
        return rows
