# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Declarative entry point for the finish-or-port verdict on a change aimed at a frozen repository."""

from pathlib import Path

from .handlers.handler_frozen_repo_change_verdict import (
    HandlerFrozenRepoChangeVerdict,
)
from .models.model_frozen_repo_change_verdict import (
    ModelFrozenRepoChangeRequest,
    ModelFrozenRepoChangeResult,
)


class NodeFrozenRepoChangeVerdictCompute:
    contract_path = Path(__file__).with_name("contract.yaml")

    def __init__(self) -> None:
        self.handler = HandlerFrozenRepoChangeVerdict()

    def handle(
        self, request: ModelFrozenRepoChangeRequest
    ) -> ModelFrozenRepoChangeResult:
        return self.handler.handle(request)
