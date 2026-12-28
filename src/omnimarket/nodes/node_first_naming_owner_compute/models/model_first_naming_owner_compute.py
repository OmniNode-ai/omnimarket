# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Models of node_first_naming_owner_compute."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelFirstNamingOwnerComputeResult(BaseModel):
    """The declared output of the node."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    first_owner: str | None
