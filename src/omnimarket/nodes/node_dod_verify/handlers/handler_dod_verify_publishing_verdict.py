# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The dod_verify run the command line starts: it puts a local_done_gate verdict on the bus (OMN-26729).

A lab host runs the local Done gate through ``python -m omnimarket.nodes.node_dod_verify``. That path
returned the completed event and dropped it, so the receipt it built reached no store and the hosted
verifier never counted the lab-only item verified. A hosted or dry run publishes nothing, and a
verdict with no receipt has nothing for the store. The topic is the one the node contract declares.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Final

import yaml

from omnimarket.enums.enum_dod_verify_execution_audience import (
    EnumDodVerifyExecutionAudience,
)
from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.models.model_dod_verify_completed_event import (
    ModelDodVerifyCompletedEvent,
)
from omnimarket.models.model_dod_verify_state import (
    ModelDodVerifyState,
    ModelEvidenceCheckResult,
)
from omnimarket.nodes.node_dod_verify.handlers.handler_dod_verify import (
    HandlerDodVerify,
)
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_start_command import (
    ModelDodVerifyStartCommand,
)

_CONTRACT: Final = Path(__file__).resolve().parents[1] / "contract.yaml"
_VERDICT_EVENT_TYPE: Final = "dod_verify.completed"


def _verdict_topic() -> str:
    """The completed-verdict topic the node contract declares for publishing."""
    contract = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    return str(contract["event_bus"]["publish_topics"][0])


class HandlerDodVerifyPublishingVerdict(HandlerDodVerify):
    """HandlerDodVerify whose run also publishes a local_done_gate verdict that carries a receipt."""

    def _verdict_publisher(self) -> DeclaredBrokerPublisher:
        """The publisher that sends a verdict on the broker this node's overlay declares."""
        return DeclaredBrokerPublisher(node="node_dod_verify")

    def run_verification(
        self,
        command: ModelDodVerifyStartCommand,
        evidence_results: list[ModelEvidenceCheckResult] | None = None,
    ) -> tuple[ModelDodVerifyState, ModelDodVerifyCompletedEvent]:
        state, event = super().run_verification(command, evidence_results)
        if (
            not command.dry_run
            and command.execution_audience
            is EnumDodVerifyExecutionAudience.LOCAL_DONE_GATE
            and (
                event.local_done_gate_receipt is not None
                or event.local_done_gate_receipts
            )
        ):
            topic = _verdict_topic()
            if self._verdict_publisher().publish(
                topic=topic,
                event_type=_VERDICT_EVENT_TYPE,
                payload=event.model_dump(mode="json"),
                event_id=str(event.correlation_id),
                correlation_id=str(event.correlation_id),
            ):
                sys.stderr.write(f"verdict published on {topic}\n")
        return state, event
