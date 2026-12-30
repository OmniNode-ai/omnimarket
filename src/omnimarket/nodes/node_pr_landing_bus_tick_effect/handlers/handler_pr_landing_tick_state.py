# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass's tick state, kept in the store (OMN-27691).

handle(ModelLandingTickStateRequest) -> ModelLandingTickStateResult appends the tick's state as records of five
topics the contract declares: the sidecar memories, the strict-slot record, the decisions and outcomes log rows and
the tick receipt. Every read is a fold over a topic's newest records, so a pass on any host reads what the last pass
wrote and no file of one host is needed. The sidecar fold is the landing controller's: a replace record resets the
sidecar to the dict it carries, a merge record lays its keys over the sidecar as it is.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from omnimarket.models.landing_tick_state import (
    EnumSidecarWrite,
    EnumTickStateLog,
    EnumTickStateStatus,
    ModelLandingTickStateRequest,
    ModelLandingTickStateResult,
    ModelTickStateTopics,
)
from omnimarket.nodes.node_pr_landing_bus_tick_effect.handlers.topic_log import (
    ProtocolTopicLog,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

TAIL_RECORDS = 5000
_LOG_TOPIC_KEY = {
    EnumTickStateLog.DECISIONS: "log_topic",
    EnumTickStateLog.OUTCOMES: "log_topic",
    EnumTickStateLog.RECEIPTS: "receipt_topic",
}


def tick_state_topics(contract_path: Path) -> ModelTickStateTopics:
    """The tick state topics of the node contract at ``contract_path``, which the boot container registers."""
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    declared = contract["tick_state"]
    return ModelTickStateTopics.model_validate(
        {
            k: str(v)
            for k, v in declared.items()
            if k in ModelTickStateTopics.model_fields
        }
    )


def _bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True).encode("utf-8")


class HandlerPrLandingTickState:
    """The topic log and the contract's topics are resolved from the container."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container
        log_key: Any = ProtocolTopicLog
        topics_key: Any = ModelTickStateTopics
        self._log: ProtocolTopicLog = container.get_service(log_key)
        self._topics: ModelTickStateTopics = container.get_service(topics_key)

    def handle(
        self, request: ModelLandingTickStateRequest
    ) -> ModelLandingTickStateResult:
        scope = request.scope
        marker = f"{scope}:{request.tick}:{request.correlation_id}"
        if self._seen(marker):
            return ModelLandingTickStateResult(
                correlation_id=request.correlation_id,
                scope=scope,
                tick=request.tick,
                status=EnumTickStateStatus.ALREADY_RECORDED,
            )
        counts = {"sidecar": 0, "slot": 0, "dec": 0, "out": 0, "rec": 0}
        if request.sidecar is not None:
            self._put(
                "sidecar_topic",
                scope,
                {
                    "tick": request.tick,
                    "ts": request.ts,
                    "write": request.sidecar_write.value,
                    "sidecar": request.sidecar,
                },
            )
            counts["sidecar"] = 1
        if request.strict_slot is not None:
            self._put("strict_slot_topic", scope, {"slot": request.strict_slot})
            counts["slot"] = 1
        for row in request.decisions:
            self._put(
                "log_topic",
                f"{scope}:{EnumTickStateLog.DECISIONS.value}",
                {"row": row},
            )
            counts["dec"] += 1
        for row in request.outcomes:
            self._put(
                "log_topic",
                f"{scope}:{EnumTickStateLog.OUTCOMES.value}",
                {"row": row},
            )
            counts["out"] += 1
        if request.receipt is not None:
            self._put("receipt_topic", scope, {"row": request.receipt})
            counts["rec"] = 1
        # the marker is written last: a request whose writes stopped part way is recorded again whole
        self._log.append(self._topics.marker_topic, marker, _bytes({"m": marker}))
        return ModelLandingTickStateResult(
            correlation_id=request.correlation_id,
            scope=scope,
            tick=request.tick,
            status=EnumTickStateStatus.RECORDED,
            sidecar_records=counts["sidecar"],
            strict_slot_records=counts["slot"],
            decision_rows=counts["dec"],
            outcome_rows=counts["out"],
            receipt_rows=counts["rec"],
        )

    def read_sidecar(self, scope: str) -> dict[str, Any]:
        side: dict[str, Any] = {}
        for value in self._values("sidecar_topic", scope):
            update = value["sidecar"]
            side = (
                dict(update)
                if value["write"] == EnumSidecarWrite.REPLACE.value
                else {**side, **update}
            )
        return side

    def read_strict_slot(self, scope: str) -> dict[str, Any]:
        values = self._values("strict_slot_topic", scope)
        return dict(values[-1]["slot"]) if values else {}

    def read_log(self, scope: str, log: EnumTickStateLog) -> list[dict[str, Any]]:
        key = scope if log is EnumTickStateLog.RECEIPTS else f"{scope}:{log.value}"
        return [v["row"] for v in self._values(_LOG_TOPIC_KEY[log], key)]

    def heartbeat(self, scope: str) -> str:
        rows = self.read_log(scope, EnumTickStateLog.RECEIPTS)
        return str(rows[-1].get("ts", "")) if rows else ""

    def _put(self, topic: str, key: str, value: dict[str, Any]) -> None:
        self._log.append(getattr(self._topics, topic), key, _bytes(value))

    def _values(self, topic: str, key: str) -> list[dict[str, Any]]:
        tail = self._log.tail(getattr(self._topics, topic), TAIL_RECORDS)
        return [json.loads(r.value) for r in tail.keyed(key)]

    def _seen(self, marker: str) -> bool:
        tail = self._log.tail(self._topics.marker_topic, TAIL_RECORDS)
        return bool(tail.keyed(marker))


__all__: list[str] = ["HandlerPrLandingTickState", "tick_state_topics"]
