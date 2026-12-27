# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ``claude_code_hook_adapter`` setting over the contract's recovery row (OMN-27486).

One optional key, ``session_recovery.deadline_ms``, read from the injected settings store (or
the one the process declares); with no record the row's ``deadline_ms`` stands. No file is read.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.overlay_store.customer_path_settings import load_store_setting

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

OVERLAY_ID = "claude_code_hook_adapter"


class ModelSessionRecoveryOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    deadline_ms: int | None = Field(default=None, gt=0)


class ModelHookAdapterOverlay(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    session_recovery: ModelSessionRecoveryOverlay = Field(
        default_factory=ModelSessionRecoveryOverlay
    )


def session_recovery_deadline_ms(
    row_deadline_ms: int,
    environ: Mapping[str, str] | None = None,
    *,
    store: ProtocolOverlayStore | None = None,
) -> int:
    """The setting's deadline when one is recorded, else the row's."""
    setting = load_store_setting(
        OVERLAY_ID,
        ModelHookAdapterOverlay,
        environ,
        store=store,
        default=ModelHookAdapterOverlay(),
    )
    return setting.session_recovery.deadline_ms or row_deadline_ms
