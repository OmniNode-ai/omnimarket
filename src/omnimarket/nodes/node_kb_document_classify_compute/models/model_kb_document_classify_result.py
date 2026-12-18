# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Classifications, the refresh decision and the pull request body."""

from typing import Self

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.nodes.node_kb_document_classify_compute.models.enum_kb_refresh_decision import (
    EnumKbRefreshDecision,
)
from omnimarket.nodes.node_kb_document_classify_compute.models.model_kb_document_classification import (
    ModelKbDocumentClassification,
)


class ModelKbDocumentClassifyResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    classifications: tuple[ModelKbDocumentClassification, ...]
    current_reference_count: int
    refresh_decision: EnumKbRefreshDecision
    pr_body: str

    @model_validator(mode="after")
    def consistent_count(self) -> Self:
        if self.current_reference_count != sum(
            c.current_reference_count for c in self.classifications
        ):
            raise ValueError("total must agree with the per-document counts")
        return self
