# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Assignees whose tickets a lane write is admitted for, read from the environment then the settings store (OMN-27663).

The ticket node refuses a write other than a comment when the ticket's assignee is not
the requesting principal. A lane never carries the operator's principal, yet every
ticket a lane is placed on is the operator's, so the writing process names the
assignees it may write for. Empty by default: behaviour is unchanged when no record is set.
"""

from __future__ import annotations

from collections.abc import Mapping

from omnibase_spi.protocols.storage import ProtocolOverlayStore

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.overlay_documents.model_ticket_write_admission_overlay import (
    ModelTicketWriteAdmissionOverlay,
)

ENV_ADMITTED_ASSIGNEES = "ONEX_TICKET_WRITE_ADMITTED_ASSIGNEES"
NODE_NAME = "node_ticket_write_admission"


def admitted_assignees(
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> frozenset[str]:
    """Casefolded admitted assignee names: the variable first, else the settings store, else empty.

    The store is the one the process's inputs declare. A store that holds no record yields the empty set; a declared store that does not answer refuses.
    """
    env = process_environment() if environ is None else environ
    raw = env.get(ENV_ADMITTED_ASSIGNEES, "").strip()
    if raw:
        return frozenset(
            item.strip().casefold() for item in raw.split(",") if item.strip()
        )
    overlay = load_store_setting(
        NODE_NAME,
        ModelTicketWriteAdmissionOverlay,
        env,
        store=store,
        default=ModelTicketWriteAdmissionOverlay(),
    )
    return frozenset(
        name.strip().casefold() for name in overlay.admitted_assignees if name.strip()
    )
