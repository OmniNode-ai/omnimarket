# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Verdict of one document and its count of current references to retired names."""

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_kb_document_classify_compute.models.enum_kb_document_verdict import (
    EnumKbDocumentVerdict,
)


class ModelKbDocumentClassification(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    path: str
    verdict: EnumKbDocumentVerdict
    current_reference_count: int
