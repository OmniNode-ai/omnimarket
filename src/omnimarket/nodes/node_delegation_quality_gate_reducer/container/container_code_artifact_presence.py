# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which handler answers ``ProtocolCodeArtifactPresence`` in this process."""

from __future__ import annotations

from typing import Final

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.handlers.handler_code_artifact_presence import (
    HandlerCodeArtifactPresence,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.models.model_code_artifact_presence import (
    ModelCodeLanguages,
)
from omnimarket.nodes.node_delegation_quality_gate_reducer.protocols.protocol_code_artifact_presence import (
    ProtocolCodeArtifactPresence,
)

CODE_ARTIFACT_PRESENCE: Final[ProtocolCodeArtifactPresence] = (
    HandlerCodeArtifactPresence()
)

#: The languages the gate has no parser for, as the node's contract declares them.
CODE_LANGUAGES: Final[ModelCodeLanguages] = ModelCodeLanguages.model_validate(
    {
        "languages": load_packaged_contract_section(
            "node_delegation_quality_gate_reducer", "code_languages"
        )
    }
)
