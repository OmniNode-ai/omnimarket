# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The evidence behind a piece's score: the key it belongs to and its size (OMN-13651).

The capsule store has no column for these, so they are kept after the row's validity scope.
"""

from __future__ import annotations

import json

from pydantic import BaseModel, ConfigDict, Field, ValidationError

# Between a row's validity scope and the evidence stored with it.
_EVIDENCE_MARK = "#"


class ModelPairedEvidence(BaseModel):
    """What a paired study measured: the key its score belongs to, and how many cases it holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    piece_id: str = Field(
        min_length=1,
        description="Stable id of the piece: a rule's id, else its content hash.",
    )
    content_revision: str = Field(
        min_length=1, description="Hash of the content that was measured."
    )
    job_kind: str = Field(min_length=1, description="Kind of job the tasks were.")
    model: str = Field(min_length=1, description="Model that answered both arms.")
    study: str = Field(min_length=1, description="Id of the paired study.")
    paired_cases: int = Field(ge=1, description="Tasks judged in both arms.")

    def study_key(self) -> str:
        """The parts that make another study's score another stored row."""
        return json.dumps(
            [self.piece_id, self.job_kind, self.model, self.study],
            separators=(",", ":"),
        )

    def stored_scope(self, validity_scope: str) -> str:
        """The stored validity scope: the row's own, then this evidence."""
        return f"{validity_scope}{_EVIDENCE_MARK}{self.model_dump_json()}"

    @classmethod
    def from_stored_scope(cls, stored: str) -> ModelPairedEvidence | None:
        """The evidence in a stored scope; None for a row written without it."""
        _, mark, text = stored.partition(_EVIDENCE_MARK)
        if not mark:
            return None
        try:
            return cls.model_validate_json(text)
        except ValidationError:
            return None


__all__ = ["ModelPairedEvidence"]
