# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the handler asks of the client it opens for the projection."""

from typing import Protocol


class ProtocolProjectionClient(Protocol):
    def close(self) -> None:
        """Release the client."""
        ...
