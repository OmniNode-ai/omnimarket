# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings document of the Concord row publisher: what the settings store may override of the contract's defaults.

Every key is optional and no default lives here: a key the document does not hold is the contract's default or comes
from the file ``--settings`` names. Nothing here holds a secret.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ModelConcordRowPublishOverlay(BaseModel):
    """The ``node_concord_row_publish_effect`` overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    store_id: str | None = Field(default=None, min_length=1)
    store_path: str | None = Field(default=None, min_length=1)
    position_path: str | None = Field(default=None, min_length=1)
    bus: Literal["kafka", "inmemory"] | None = None
    bus_lane: str | None = Field(default=None, min_length=1)
    kafka_bootstrap: str | None = Field(default=None, min_length=1)
    workspace_root: str | None = Field(default=None, min_length=1)


__all__ = ["ModelConcordRowPublishOverlay"]
