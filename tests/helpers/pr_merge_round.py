# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed stand-ins of a merge round for orchestrator tests whose subject is elsewhere.

The merge answer names the change it was called for and carries a node id; the
read says that change landed in the ``main`` branch. A test that wants a change
confirmed gives its inventory record ``base_ref="main"``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.events.pr_arm_gate import EnumArmDecision
from omnimarket.models.model_pr_sweep_conclusion import EnumPrMergeAction
from omnimarket.nodes.node_pr_lifecycle_merge_effect.models.model_merge_result import (
    ModelPrMergeResult,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.plugin import (
    register_pr_sweep_providers,
)
from omnimarket.nodes.node_pr_watcher_closure_reconcile_effect.models.model_pr_watcher_closure_reconcile import (
    ModelPrNodeState,
)


def answered_merge(
    command: Any, action: EnumPrMergeAction = EnumPrMergeAction.ENQUEUED
) -> ModelPrMergeResult:
    return ModelPrMergeResult(
        correlation_id=command.correlation_id,
        pr_number=command.pr_number,
        repo=command.repo,
        action=action,
        node_id=f"{command.repo}#{command.pr_number}",
        merge_action=f"invented {action.value}",
        completed_at=datetime.now(tz=UTC),
    )


class LandedReads:
    """Reads every ``repo#number`` node id as landed in ``main``."""

    def read_states(self, node_ids: Sequence[str]) -> dict[str, ModelPrNodeState]:
        return {
            node_id: ModelPrNodeState(
                node_id=node_id,
                state="MERGED",
                merged_at="2030-01-02T03:04:05Z",
                repository=node_id.rsplit("#", 1)[0],
                pr_number=int(node_id.rsplit("#", 1)[1]),
                base_ref_name="main",
            )
            for node_id in node_ids
        }


class ArmEveryGate:
    async def handle(self, request: Any) -> EnumArmDecision:
        return EnumArmDecision.ARM


class UnreadReads:
    """Answers for no id: every change of a round stays unconfirmed."""

    def read_states(self, node_ids: Sequence[str]) -> dict[str, ModelPrNodeState]:
        return {}


def sweep_container(reader: Any = None) -> ModelONEXContainer:
    """A container with the sweep's three providers over the given reader."""
    container = ModelONEXContainer()
    run_coro_sync(
        register_pr_sweep_providers(container, merged_reader=reader or UnreadReads())
    )
    return container
