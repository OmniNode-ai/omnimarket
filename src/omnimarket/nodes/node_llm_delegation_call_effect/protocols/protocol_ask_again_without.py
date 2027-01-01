# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Says whether a refused call is worth asking again without what onex added to it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, Protocol, runtime_checkable

#: What onex adds to a call: the file tools, or the wish for an answer in parts.
Added = Literal["tools", "parts"]


@runtime_checkable
class ProtocolAskAgainWithout(Protocol):
    """Says whether a refused call is worth asking again without what onex added to it."""

    def handle(
        self, refused: object, payload: Mapping[str, Any], added: Added
    ) -> bool: ...
