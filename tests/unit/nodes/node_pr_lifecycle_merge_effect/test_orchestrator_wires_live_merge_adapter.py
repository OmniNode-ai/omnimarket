# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Regression tests for Track A live merge wiring."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from omnibase_core.protocols.event_bus.protocol_event_bus_publisher import (
    ProtocolEventBusPublisher,
)

from omnimarket.models.model_pr_sweep_conclusion import EnumPrMergeAction
from omnimarket.nodes.node_pr_lifecycle_merge_effect.handlers.adapter_github_merge_queue import (
    GitHubMergeQueueAdapter,
)
from omnimarket.nodes.node_pr_lifecycle_merge_effect.handlers.handler_pr_lifecycle_merge import (
    HandlerPrLifecycleMerge,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
    HandlerPrLifecycleOrchestrator,
)
from omnimarket.nodes.node_pr_lifecycle_orchestrator.protocols.protocol_sub_handlers import (
    EnumPrCategory,
    TriageRecord,
)
from tests.helpers.pr_merge_round import answered_merge, sweep_container


@pytest.mark.unit
class TestOrchestratorWiresLiveMergeAdapter:
    def test_default_merge_handler_has_live_adapter_not_noop(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:

        monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
        orch = HandlerPrLifecycleOrchestrator(
            event_bus=MagicMock(spec=ProtocolEventBusPublisher),
            container=sweep_container(),
        )
        orch._ensure_sub_handlers()

        merge = orch._merge
        assert isinstance(merge, HandlerPrLifecycleMerge)
        assert isinstance(merge._github, GitHubMergeQueueAdapter), (
            "Track A green-PR merge must use the live merge-queue adapter; "
            "there is no production no-op fallback."
        )

    async def test_merge_fanout_requests_merge_queue(self) -> None:
        class _RecordingMerge:
            def __init__(self) -> None:
                self.commands: list[Any] = []

            async def handle(self, command: Any) -> object:
                self.commands.append(command)

                return answered_merge(command)

        class _ArmGate:
            async def handle(self, request: object) -> object:
                from omnimarket.events.pr_arm_gate import EnumArmDecision

                return EnumArmDecision.ARM

        recorder = _RecordingMerge()
        orch = HandlerPrLifecycleOrchestrator(
            event_bus=MagicMock(spec=ProtocolEventBusPublisher),
            merge=recorder,
            arm_gate=_ArmGate(),
            container=sweep_container(),
        )

        result = await orch._call_merge_fanout(
            correlation_id=uuid4(),
            prs_to_merge=(
                TriageRecord(
                    pr_number=42,
                    repo="OmniNode-ai/omnimarket",
                    category=EnumPrCategory.GREEN,
                    block_reason="",
                ),
            ),
            dry_run=False,
        )

        assert [o.action for o in result.outcomes] == [EnumPrMergeAction.ENQUEUED]
        assert len(recorder.commands) == 1
        command = recorder.commands[0]
        assert command.use_merge_queue is True
