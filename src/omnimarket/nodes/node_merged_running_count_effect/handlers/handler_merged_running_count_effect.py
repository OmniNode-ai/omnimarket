# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the count's sources through the container and call the pure compute node."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from omnimarket.models.model_merged_running_count import (
    ModelMergedRunningCountRequest,
    ModelMergedRunningSnapshot,
    ModelMrcEvidenceRead,
)
from omnimarket.nodes.node_merged_running_count_compute.handlers.handler_merged_running_count import (
    HandlerMergedRunningCount,
)
from omnimarket.nodes.node_merged_running_count_effect.models.model_merged_running_count_run import (
    ModelMergedRunningCountRunRequest,
    ModelMergedRunningCountRunResult,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_contract_config import (
    load_contract_config,
)
from omnimarket.protocols.protocol_merged_running_sources import (
    ProtocolMergedRunningSources,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer


class HandlerMergedRunningCountEffect:
    """Boundary of the count: every read happens in the sources the container resolves, none in the compute node."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def _sources(self) -> ProtocolMergedRunningSources:
        key: Any = ProtocolMergedRunningSources
        sources: ProtocolMergedRunningSources = self._container.get_service(key)
        return sources

    def handle(
        self, request: ModelMergedRunningCountRunRequest
    ) -> ModelMergedRunningCountRunResult:
        result, _ = self._run(request)
        return result

    def snapshot(
        self, request: ModelMergedRunningCountRunRequest
    ) -> ModelMergedRunningSnapshot:
        """Return the same evidence the count used, including any unread cause."""
        result, evidence = self._run(request)
        return ModelMergedRunningSnapshot(count=result.count, evidence=evidence)

    def _run(
        self, request: ModelMergedRunningCountRunRequest
    ) -> tuple[ModelMergedRunningCountRunResult, ModelMrcEvidenceRead]:
        sources = self._sources()
        prs = sources.read_prs()
        adopted = sources.read_evidence()
        deployed = sources.read_deployed_evidence()
        evidence = (*adopted, *deployed.evidence)
        unread = (
            (f"deployed: {deployed.unread_cause}",) if deployed.unread_cause else ()
        )
        count = HandlerMergedRunningCount().handle(
            ModelMergedRunningCountRequest(
                now=request.now or datetime.now(UTC),
                config=request.config or load_contract_config(),
                prs=prs,
                evidence=evidence,
                evidence_unread=unread,
                hosts=sources.read_hosts(),
                live_lanes=sources.read_live_lanes(),
            )
        )
        result = ModelMergedRunningCountRunResult(
            count=count,
            pr_records_read=len(prs),
            evidence_records_read=len(evidence),
        )
        return result, ModelMrcEvidenceRead(
            evidence=evidence, unread_cause=deployed.unread_cause
        )
