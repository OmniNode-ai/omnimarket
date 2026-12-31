# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which reply's contract evidence a failed terminal carries (OMN-28794).

A failed run can hand back an earlier draft, or end after a reply with no
further reply at all. The evidence names the model that answered and the digest
of its text, so it must be the evidence of the reply the answer came from, never
of a later one.
"""

from __future__ import annotations

from omnibase_core.models.delegation.wire import ModelDelegationContractEvidence


class HandlerTerminalEvidence:
    """The ``response_contract_evidence`` payload field, or no field."""

    def handle(
        self,
        *,
        draft: str,
        draft_evidence: ModelDelegationContractEvidence | None,
        latest_evidence: ModelDelegationContractEvidence | None,
    ) -> dict[str, object]:
        """``draft`` is the earlier text the terminal returns, empty when none.

        With a draft, only that draft's evidence goes with it. Without one, the
        latest reply's evidence says which model answered. A run with no reply,
        or a reply with no contract, adds no field.
        """
        evidence = draft_evidence if draft else latest_evidence
        if evidence is None:
            return {}
        return {"response_contract_evidence": evidence.model_dump(mode="json")}
