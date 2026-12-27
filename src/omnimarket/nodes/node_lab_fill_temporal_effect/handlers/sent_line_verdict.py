# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reading of one sent line (OMN-28592)."""

from __future__ import annotations

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    EnumSentLineVerdict,
    ModelSentLine,
    ModelStartEvidence,
)


def judge_sent_line(
    send: ModelSentLine, evidence: ModelStartEvidence
) -> EnumSentLineVerdict:
    candidates = []
    if evidence.end_at is not None and evidence.end_at > send.started_at:
        candidates.append((evidence.end_at, 3))
    if evidence.claim_at is not None and evidence.claim_at > send.started_at:
        candidates.append((evidence.claim_at, 2))
    if evidence.failed_at is not None and evidence.failed_at > send.started_at:
        candidates.append((evidence.failed_at, 1))
    if not candidates:
        return (
            EnumSentLineVerdict.HOLD if send.clock_passed else EnumSentLineVerdict.WAIT
        )
    newest = max((t for t, _ in candidates))
    best_priority = max((p for t, p in candidates if t == newest))
    return (
        EnumSentLineVerdict.STARTED
        if best_priority >= 2
        else EnumSentLineVerdict.FAILED
    )
