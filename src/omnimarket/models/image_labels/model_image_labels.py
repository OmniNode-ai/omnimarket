# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What is asked of the image labels read, what it answers and the one stored setting it needs (OMN-26906, AC5).

Shared by node_image_labels_read_effect, which answers, and node_sprint_closer_effect, which asks. An image whose
labels were not read carries the reason.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ModelImageRead(BaseModel):
    """One image reference and the labels of each runnable manifest behind its digest."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    image: str
    labels: tuple[dict[str, str], ...] = ()
    reason: str = ""


class ModelImageLabelsReadRequest(BaseModel):
    """One ``repository@digest`` to read and where its registry is."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_address: str
    image: str


class ModelImageLabelsReadSettings(BaseModel):
    """The stored record of node_image_labels_read_effect; no value of it is in any file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    registry_call_timeout_seconds: int = Field(ge=1)


__all__ = [
    "ModelImageLabelsReadRequest",
    "ModelImageLabelsReadSettings",
    "ModelImageRead",
]
