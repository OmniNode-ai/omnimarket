# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers each part the reading and the proof handlers ask for."""

from typing import Final

from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_landing_proof_gate import (
    HandlerLandingProofGate,
)
from omnimarket.nodes.node_landing_proof_gate_compute.handlers.handler_ledger_notice_fold import (
    LedgerRowsReader,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.container.container_delivery_reads import (
    HandlerRequiredRollup,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_gateway_proof_read import (
    GatewayProofReader,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_projection_page import (
    HandlerProjectionPage,
    ProjectionPageError,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_proof_notice_rows import (
    HandlerProofNoticeRows,
)
from omnimarket.nodes.node_rsd_delivery_evidence_effect.handlers.handler_red_timing import (
    HandlerRedTiming,
)

RED_TIMING: Final[HandlerRedTiming] = HandlerRedTiming()
REQUIRED_ROLLUP: Final[HandlerRequiredRollup] = HandlerRequiredRollup()

__all__ = [
    "RED_TIMING",
    "REQUIRED_ROLLUP",
    "GatewayProofReader",
    "HandlerLandingProofGate",
    "HandlerProjectionPage",
    "HandlerProofNoticeRows",
    "LedgerRowsReader",
    "ProjectionPageError",
]
