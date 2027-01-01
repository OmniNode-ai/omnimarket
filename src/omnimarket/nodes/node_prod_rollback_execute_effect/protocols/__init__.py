# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one injected effect of the rollback executor: production itself.

Split into a write and a read so a test can assert the write was never called,
which is what AC2 and AC3 are about. Failing closed is the rule on the read: a
serving digest that cannot be read is reported None and the executor treats that
as a failure, never as a pass.
"""

from __future__ import annotations

from typing import Protocol

__all__: list[str] = ["ProtocolProdRuntimePin"]


class ProtocolProdRuntimePin(Protocol):
    """Pins the production runtime to a digest and reads back what it serves."""

    def pin_to_digest(self, digest: str, initiated_by: str) -> bool:
        """Pin production to ``digest``. True when the cluster accepted the write."""
        ...

    def serving_digest(self) -> str | None:
        """The digest production serves now, or None when it cannot be read."""
        ...
