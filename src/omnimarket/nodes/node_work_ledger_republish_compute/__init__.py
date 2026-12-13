# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Accepted-row to old row topic republish mapping node (OMN-19609, plan L12)."""

from omnimarket.models.work_ledger_republish import (
    ModelWorkLedgerRepublishRequest,
)
from omnimarket.nodes.node_work_ledger_republish_compute.handlers.handler_work_ledger_republish import (
    HandlerWorkLedgerRepublish,
)


class NodeWorkLedgerRepublishCompute(HandlerWorkLedgerRepublish):
    """Declarative entrypoint."""


__all__ = [
    "HandlerWorkLedgerRepublish",
    "ModelWorkLedgerRepublishRequest",
    "NodeWorkLedgerRepublishCompute",
]
