# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The request of the snapshot node's overlay load (OMN-28101)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.host_store_environment import host_store_environment


class ModelSnapshotOverlayLoadRequest(BaseModel):
    """The inputs this process was started with; they say which instance it is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    environ: dict[str, str] = Field(default_factory=host_store_environment)


__all__: list[str] = ["ModelSnapshotOverlayLoadRequest"]
