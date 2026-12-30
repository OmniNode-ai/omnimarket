# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Hides what a model must not get of one file's text."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from omnimarket.models.file_secret_hide import (
    ModelFileSecretHideRequest,
    ModelFileSecretHideResult,
)


@runtime_checkable
class ProtocolFileSecretHide(Protocol):
    """Hides what a model must not get of one file's text."""

    def handle(
        self, request: ModelFileSecretHideRequest
    ) -> ModelFileSecretHideResult: ...
