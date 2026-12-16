# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""ProtocolCloudRunProjection over the delegation projection writer."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any


class AdapterCloudRunProjection:
    """Builds the projection writer on first use, never before.

    The writer loads its projection contract when it is created, and a run already
    stored (or a receipt refused) needs no writer at all, so a missing contract must
    not surface on those paths.
    """

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory

    def handle(self, payload: dict[str, Any]) -> object:
        return self._factory().handle(payload)
