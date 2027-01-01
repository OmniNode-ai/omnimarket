# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing window's document read and its two decisions, shared by both halves of the lander (OMN-28609)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime
from typing import TYPE_CHECKING

from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayError,
    NodeOverlayStoreUnansweredError,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_refusal import (
    EnumPrLandingWindowRefusal,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_row_step import (
    EnumPrLandingWindowRowStep,
)
from omnimarket.models.pr_landing_window.enum_pr_landing_window_state import (
    EnumPrLandingWindowState,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_grant import (
    ModelPrLandingWindowGrant,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_row import (
    ModelPrLandingWindowRow,
)
from omnimarket.models.pr_landing_window.model_pr_landing_window_setting import (
    ModelPrLandingWindowSetting,
    ModelPrLandingWindowStoredSetting,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

WINDOW_SETTING_ID = "landing_window"


def read_window_document(
    model: type[ModelPrLandingWindowSetting],
    *,
    environ: Mapping[str, str] | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelPrLandingWindowStoredSetting | None:
    """The stored document and its revision from one read; None only when there is no such record.

    A new store is built from the process's declared inputs on each call, so no copy of an earlier read is served.
    A store that does not answer, or a malformed record, raises and is never read as "not set".
    """
    env = os.environ if environ is None else environ
    chosen = (
        store
        if store is not None
        else customer_path_settings.declared_store_from_inputs(WINDOW_SETTING_ID, env)
    )
    if chosen is None:
        return None
    try:
        record = customer_path_settings.read_store_record(chosen, WINDOW_SETTING_ID)
    except Exception as exc:
        raise NodeOverlayStoreUnansweredError(
            f"{WINDOW_SETTING_ID}: the settings store did not answer ({type(exc).__name__})",
            overlay_id=WINDOW_SETTING_ID,
        ) from None
    if record is None:
        return None
    revision = record.get("revision")
    try:
        document = model.model_validate(record.get("document"))
        return ModelPrLandingWindowStoredSetting.model_validate(
            {**document.model_dump(), "revision": revision}
        )
    except ValueError as exc:
        raise NodeOverlayError(
            f"{WINDOW_SETTING_ID}: the stored record is invalid ({type(exc).__name__})"
        ) from None


def window_row_step(
    row_stored: bool, row: ModelPrLandingWindowRow | None, grant_number: int
) -> EnumPrLandingWindowRowStep | EnumPrLandingWindowRefusal:
    """May the row for ``grant_number`` be opened, kept, or neither."""
    if row_stored and row is None:
        return EnumPrLandingWindowRefusal.ROW_UNREADABLE
    if not row_stored:
        return (
            EnumPrLandingWindowRowStep.OPEN
            if grant_number == 1
            else EnumPrLandingWindowRefusal.NUMBER_NOT_NEXT
        )
    assert row is not None
    if grant_number == row.window_number:
        return (
            EnumPrLandingWindowRowStep.KEEP
            if row.state is EnumPrLandingWindowState.OPEN
            else EnumPrLandingWindowRefusal.WINDOW_NOT_OPEN
        )
    if grant_number != row.window_number + 1:
        return EnumPrLandingWindowRefusal.NUMBER_NOT_NEXT
    if row.state is EnumPrLandingWindowState.OPEN:
        return (
            EnumPrLandingWindowRowStep.RETIRE
            if row.dispatch_id is None
            else EnumPrLandingWindowRefusal.EARLIER_NOT_SETTLED
        )
    if row.state in (
        EnumPrLandingWindowState.CLOSED,
        EnumPrLandingWindowState.UNSENT,
        EnumPrLandingWindowState.RECONCILED,
    ):
        return EnumPrLandingWindowRowStep.REPLACE
    return EnumPrLandingWindowRefusal.EARLIER_NOT_SETTLED


def grant_fit(
    grant: ModelPrLandingWindowGrant | None,
    *,
    revision_read: int,
    revision_asked: int,
    window_number: int,
    repository: str,
    pr_number: int,
    pr_node_id: str,
    head_sha: str,
    base_ref: str,
    ticket: str,
    method: str,
    now: datetime,
) -> EnumPrLandingWindowRefusal | None:
    """Why the stored grant does not fit this target, or None when it does."""
    if grant is None:
        return EnumPrLandingWindowRefusal.NO_GRANT
    if revision_read != revision_asked:
        return EnumPrLandingWindowRefusal.GRANT_CHANGED
    if grant.expires_at <= now:
        return EnumPrLandingWindowRefusal.EXPIRED_GRANT
    if grant.window_number != window_number:
        return EnumPrLandingWindowRefusal.MISMATCH_WINDOW_NUMBER
    if grant.repository != repository:
        return EnumPrLandingWindowRefusal.MISMATCH_REPOSITORY
    if grant.pr_number != pr_number:
        return EnumPrLandingWindowRefusal.MISMATCH_PR_NUMBER
    if grant.pr_node_id != pr_node_id:
        return EnumPrLandingWindowRefusal.MISMATCH_PR_NODE_ID
    if grant.head_sha != head_sha:
        return EnumPrLandingWindowRefusal.MISMATCH_HEAD_SHA
    if grant.base_ref != base_ref:
        return EnumPrLandingWindowRefusal.MISMATCH_BASE_REF
    if grant.ticket != ticket:
        return EnumPrLandingWindowRefusal.MISMATCH_TICKET
    if grant.method != method:
        return EnumPrLandingWindowRefusal.MISMATCH_METHOD
    return None
