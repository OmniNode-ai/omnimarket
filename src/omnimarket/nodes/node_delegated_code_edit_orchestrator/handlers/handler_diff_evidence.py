# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The evidence available from a code job diff read (OMN-26666)."""

from omnimarket.models.model_code_job_diff_facts import DiffFacts
from omnimarket.nodes.node_delegated_code_edit_orchestrator.protocols.protocol_delegated_code_edit_ports import (
    DiffReading,
)


class HandlerDiffEvidence:
    """Choose the path evidence that the final receipt may rely on."""

    def handle(self, reading: str | DiffReading, complete: bool) -> DiffFacts:
        """Return the facts available from one read."""
        empty = DiffFacts(
            tracked_paths=(),
            added_paths=(),
            reads_complete=False,
            bytes_omitted=False,
        )
        if not isinstance(reading, DiffReading):
            return empty
        facts = getattr(reading, "facts", None)
        if not isinstance(facts, DiffFacts):
            return empty
        if not (
            isinstance(facts.tracked_paths, tuple)
            and all(isinstance(path, str) for path in facts.tracked_paths)
            and isinstance(facts.added_paths, tuple)
            and all(isinstance(path, str) for path in facts.added_paths)
            and isinstance(facts.reads_complete, bool)
            and isinstance(facts.bytes_omitted, bool)
        ):
            return empty
        return DiffFacts(
            tracked_paths=facts.tracked_paths,
            added_paths=facts.added_paths,
            reads_complete=facts.reads_complete and complete,
            bytes_omitted=facts.bytes_omitted,
        )
