# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The records the judging of sent lines hands to the pass (OMN-28592)."""

from __future__ import annotations

from datetime import datetime
from typing import NamedTuple

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_send_reading import (
    ModelFailedProof,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    EnumSentLineVerdict,
)


class _SentVerdict(NamedTuple):
    send_no: int
    verdict: EnumSentLineVerdict
    proof: ModelFailedProof | None


class _JudgedCrash(NamedTuple):
    """The one end that won the judging of send ``send_no``; every write that follows names that send."""

    send_no: int
    at: datetime


class _Judged(NamedTuple):
    verdicts: dict[str, _SentVerdict]
    crashes: dict[str, _JudgedCrash]
