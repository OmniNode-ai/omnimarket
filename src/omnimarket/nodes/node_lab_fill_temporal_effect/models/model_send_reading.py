# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the frame holds of one sent line beside the typed evidence (OMN-28592)."""

from __future__ import annotations

from typing import Any

from pydantic import AwareDatetime, BaseModel, ConfigDict

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_sent_line import (
    ModelStartEvidence,
)

_FROZEN = ConfigDict(frozen=True, extra="forbid")

__all__ = [
    "ModelFailedProof",
    "ModelLastLook",
    "ModelSendReading",
    "ModelSentRows",
    "ModelSentRowsReading",
]


class ModelFailedProof(BaseModel):
    """One row that proves a failed start: exit 75 is the host's refusal, any other code the runner's own."""

    model_config = _FROZEN

    at: AwareDatetime
    code: int
    said: str


class ModelSendReading(BaseModel):
    """A complete reading of one lane. A lane whose reading was cut, failed or ambiguous has none."""

    model_config = _FROZEN

    evidence: ModelStartEvidence
    #: The failed starts proven at the newest instant of one.
    proofs: tuple[ModelFailedProof, ...] = ()
    #: The kinds of the ends at the newest instant of one: an empty string is an ordinary end.
    end_kinds: tuple[str, ...] = ()
    #: The instants of the failed starts a row reports for another ticket than the send's: no proof of this send.
    other_ticket_at: tuple[AwareDatetime, ...] = ()
    #: The mark a stored reading reached; None where the reading was taken for this answer.
    upto: AwareDatetime | None = None
    #: The proof a stored reading has read every day again for, up to a mark taken after it; empty when there is none.
    full_id: str = ""


class ModelLastLook(BaseModel):
    """What the last look before a second start read of one line."""

    model_config = _FROZEN

    reading: ModelSendReading
    #: The newest end of the lane after the send, of any run, and the kinds of the ends at that instant.
    lane_end_at: AwareDatetime | None
    lane_end_kinds: tuple[str, ...] = ()


class ModelSentRows(BaseModel):
    """The rows read of one lane, and when its line was sent."""

    model_config = _FROZEN

    sent_at: AwareDatetime
    rows: tuple[dict[str, Any], ...] = ()


class ModelSentRowsReading(BaseModel):
    model_config = _FROZEN

    #: None when the rows are ambiguous.
    reading: ModelSendReading | None
