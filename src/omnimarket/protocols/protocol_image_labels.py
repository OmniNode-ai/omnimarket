# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The labels behind one image digest, as the running-build reading asks for them (OMN-26906, AC5)."""

from __future__ import annotations

from typing import Protocol

from omnimarket.models.image_labels.model_image_labels import (
    ModelImageLabelsReadRequest,
    ModelImageRead,
)


class ProtocolImageLabels(Protocol):
    """One registry read; an image that was not read carries the reason, never empty labels."""

    def handle(self, request: ModelImageLabelsReadRequest) -> ModelImageRead: ...


__all__ = ["ProtocolImageLabels"]
