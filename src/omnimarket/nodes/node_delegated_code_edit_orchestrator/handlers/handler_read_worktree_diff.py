# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The diff of one worktree, with a failed git read surfaced (OMN-28279)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_code_contract_score_effect import READ_CODE_DRAFT
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DiffReadError,
    DiffReading,
)


class HandlerReadWorktreeDiff:
    """Expose a read-only Git effect through the existing code-edit protocol."""

    def handle(self, root: Path, env: dict[str, str]) -> DiffReading:
        """Keep the available text and evidence on a partial read."""
        text, facts, failed = READ_CODE_DRAFT.handle(root, env)
        reading = DiffReading(text)
        reading.facts = facts
        if failed:
            raise DiffReadError("; ".join(failed), reading)
        return reading
