# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The backend a delegated code edit is asked to pin its model turns to (OMN-28947)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelDelegatePinRequest(BaseModel):
    """One backend id to resolve into a pin."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    backend_id: str
