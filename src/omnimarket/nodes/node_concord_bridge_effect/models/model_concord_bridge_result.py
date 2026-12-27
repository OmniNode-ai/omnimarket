# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the Concord bridge node wrote."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelConcordBridgeResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    written: tuple[str, ...]
