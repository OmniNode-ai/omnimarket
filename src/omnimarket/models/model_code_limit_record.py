# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store's record of the code answer limits (OMN-28659).

Kept apart from ``model_code_job``: only the limit's reader takes this record, and the models that cross into the
split and recombine nodes import nothing from the overlay store.
"""

from __future__ import annotations

from collections.abc import Mapping

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from omnimarket.models.model_code_job import ModelCodeAnswerLimits
from omnimarket.models.overlay_store.model_overlay_store import document_digest

#: The settings store record that holds the limits, per served model.
CODE_ANSWER_LIMITS_OVERLAY_ID = "code_answer_size_limits"


class ModelCodeLimitRecord(BaseModel):
    """The settings store's record of the limits, as far as the limit's reader takes it (OMN-28659).

    The digest is checked as ``ModelOverlayStoreRecord`` checks it. A record that names no overlay, or states no
    revision, gives neither revision nor digest.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    document: dict[str, JsonValue]
    limits: ModelCodeAnswerLimits
    overlay_id: str | None = None
    revision: int | None = Field(default=None, ge=0, strict=True)
    digest: str | None = None

    @model_validator(mode="before")
    @classmethod
    def _unnamed_gives_no_identity(cls, data: object) -> object:
        if not isinstance(data, Mapping):
            return data
        document = data.get("document")
        named = data if "overlay_id" in data else {"document": document}
        return {**named, "limits": document}

    @model_validator(mode="after")
    def _identity_fits(self) -> ModelCodeLimitRecord:
        stated = self.model_fields_set
        if "overlay_id" in stated and self.overlay_id != CODE_ANSWER_LIMITS_OVERLAY_ID:
            raise ValueError("the record names another overlay")
        if "digest" in stated and self.digest != document_digest(self.document):
            raise ValueError("the digest is not the document's hash")
        if "revision" not in stated:
            return self.model_copy(update={"digest": None})
        if self.revision is None or "digest" not in stated:
            raise ValueError("a revision is a whole number beside a digest")
        return self


__all__ = ["CODE_ANSWER_LIMITS_OVERLAY_ID", "ModelCodeLimitRecord"]
