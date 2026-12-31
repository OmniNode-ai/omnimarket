# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which reply's contract evidence a terminal may carry beside its content.

OMN-28794. A failed run can hand back an earlier reply's retained draft while
the workflow holds the latest reply's record. The record names the model that
answered and the digest of its text, so it may ride a terminal only beside
content from the same reply: when the terminal's text is a retained draft and
the latest reply yielded no deliverable, there is no record to pair with it.
Every way out asks this one handler, so the rule cannot disagree with itself.
"""

from __future__ import annotations

from omnibase_core.models.delegation.wire import ModelDelegationContractEvidence


class HandlerTerminalEvidence:
    """The contract evidence one terminal may carry, or ``None``."""

    def handle(
        self,
        *,
        content: str,
        inference_content: str | None,
        evidence: ModelDelegationContractEvidence | None,
    ) -> ModelDelegationContractEvidence | None:
        """``content`` is the text the terminal returns.

        ``inference_content`` is the latest reply's own deliverable, empty when
        extraction withheld it. Content retained from an earlier reply
        (non-empty terminal text while the latest reply yielded none) pairs
        with no record: the only record in hand belongs to another reply.
        Every other shape keeps the record the workflow holds.
        """
        if content and not inference_content:
            return None
        return evidence
