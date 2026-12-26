# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ticket node's read settings from the settings store (OMN-27938).

How many tickets a read_batch reads at once (else the contract's value), and the oldest kept copy a
read may be answered with (else none).
"""

from __future__ import annotations

import logging
from pathlib import Path

import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_ticket_read_batch_overlay import (
    ModelTicketReadBatchOverlay,
)

NODE_NAME = "node_create_ticket"
_LOG = logging.getLogger(__name__)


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


def read_copy_reader_max_age_s(*, store: ProtocolOverlayStore | None = None) -> int:
    """The max_age_s a reader that reads a ticket again within minutes passes (OMN-27938).

    It is the settings store's ceiling on a copy's age. 0, a live read, with no record or
    with a store that does not answer: an unread setting never fails the ticket read.
    """
    try:
        return read_copy_max_age_ceiling(store=store)
    except Exception as exc:
        _LOG.warning(
            "ticket read: copy age unread (%s), reading live", type(exc).__name__
        )
        return 0
