# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Documents to classify, the retired names, and the refresh state."""

from pydantic import BaseModel, ConfigDict

from omnimarket.nodes.node_kb_document_classify_compute.models.model_kb_document import (
    ModelKbDocument,
)
from omnimarket.nodes.node_kb_document_classify_compute.models.model_kb_refresh_state import (
    ModelKbRefreshState,
)


class ModelKbDocumentClassifyRequest(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    documents: tuple[ModelKbDocument, ...]
    retired_names: tuple[str, ...]
    refresh: ModelKbRefreshState
