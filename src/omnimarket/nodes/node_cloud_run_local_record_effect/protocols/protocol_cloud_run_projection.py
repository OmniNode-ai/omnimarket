# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one write of the cloud run recorder: folding a delegation terminal into the store."""

from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class ProtocolCloudRunProjection(Protocol):
    """Writes one delegation-completed event (with its ``_db``) into the local store."""

    def handle(self, payload: dict[str, Any]) -> object: ...
