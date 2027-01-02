# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerServeCommands: one pass over the node's command topics, answering each command with a terminal event."""

from __future__ import annotations

import json
import uuid
from typing import Any

from pydantic import BaseModel, ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import envelope_bytes_for
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_attribution_record import (
    ModelPublishRecordRequest,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_collect_serve import (
    ModelCollectServeEvidence,
    ModelServePassRequest,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_miss_collect import (
    ModelCollectRequest,
)

EXIT_OK = 0
EXIT_ANSWER_FAILED = 1
COLLECT_OPERATION = "collect_nightly"
PUBLISH_OPERATION = "publish_attribution_record"


class HandlerServeCommands:
    """EFFECT handler. A handler failure leaves that command unanswered; the sender times out and reads it missed."""

    def handle(self, request: ModelServePassRequest) -> ModelCollectServeEvidence:
        records = answered = unreadable = failed = 0
        statuses: list[str] = []
        correlation_ids: list[str] = []
        operations: dict[str, tuple[type[BaseModel], Any]] = {
            COLLECT_OPERATION: (ModelCollectRequest, request.collect),
            PUBLISH_OPERATION: (ModelPublishRecordRequest, request.record),
        }
        for route in request.routes:
            model, run = operations[route.operation]
            if run is None:
                continue
            raws = request.read(route.command_topic)
            records += len(raws)
            for raw in raws:
                parsed = self._parse(raw, model)
                if parsed is None:
                    unreadable += 1
                    continue
                command, correlation = parsed
                try:
                    result = run(command)
                except Exception:
                    failed += 1
                    continue
                body = result.model_dump(mode="json")
                request.publish(
                    route.terminal_topic,
                    envelope_bytes_for(route.terminal_topic, body, correlation),
                    str(correlation),
                )
                answered += 1
                statuses.append(str(body["status"]))
                correlation_ids.append(str(correlation))
        return ModelCollectServeEvidence(
            topic=request.routes[0].command_topic,
            records=records,
            answered=answered,
            unreadable=unreadable,
            failed=failed,
            exit_code=EXIT_ANSWER_FAILED if failed else EXIT_OK,
            statuses=tuple(statuses),
            correlation_ids=tuple(correlation_ids),
        )

    def _parse(
        self, raw: str, model: type[BaseModel]
    ) -> tuple[BaseModel, uuid.UUID] | None:
        """The request and correlation id a command envelope carries, or None when it is neither."""
        try:
            document: Any = json.loads(raw)
            payload = document.get("payload", document)
            correlation = uuid.UUID(str(document["correlation_id"]))
            return model.model_validate(payload), correlation
        except (ValueError, KeyError, AttributeError, TypeError, ValidationError):
            return None


__all__: list[str] = ["HandlerServeCommands"]
