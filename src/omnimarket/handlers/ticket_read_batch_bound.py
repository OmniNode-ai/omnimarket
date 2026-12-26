# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's read settings from the settings store (OMN-27938).

How many tickets a read_batch reads at once (else the contract's value), and the oldest kept copy a
read may be answered with (else none).
"""

from __future__ import annotations

from pathlib import Path

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_ticket_read_batch_overlay import (
    ModelTicketReadBatchOverlay,
)

NODE_NAME = "node_create_ticket"


def read_batch_concurrency(
    contract_path: Path, *, store: ProtocolOverlayStore | None = None
) -> int:
    """The bound on concurrent ticket reads; a declared store that does not answer refuses."""
    overlay = load_store_setting(
        NODE_NAME,
        ModelTicketReadBatchOverlay,
        process_environment(),
        store=store,
        default=ModelTicketReadBatchOverlay(),
    )
    if overlay.read_batch_max_concurrent_reads is not None:
        return overlay.read_batch_max_concurrent_reads
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    declared = contract["read_batch"]["max_concurrent_reads"]
    if not isinstance(declared, int) or declared < 1:
        raise ValueError(
            f"{contract_path} read_batch.max_concurrent_reads must be a positive integer"
        )
    return declared


def read_copy_max_age_ceiling(*, store: ProtocolOverlayStore | None = None) -> int:
    """Seconds a kept copy may be at most; 0, so every read is live, with no record."""
    overlay = load_store_setting(
        NODE_NAME,
        ModelTicketReadBatchOverlay,
        process_environment(),
        store=store,
        default=ModelTicketReadBatchOverlay(),
    )
    return overlay.read_copy_max_age_ceiling_s or 0


def comment_page_limit(contract_path: Path) -> int:
    """The contract's page bound for list_comments; past it the answer is incomplete."""
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    limit = contract["list_comments"]["page_limit"]
    if not isinstance(limit, int) or limit < 1:
        raise ValueError(f"{contract_path} list_comments.page_limit must be >= 1")
    return limit
