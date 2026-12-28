# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Drive a session-phase node the way the runtime does (OMN-21049).

Matcher, dispatch callback and result applier are the runtime's own, built from
the node's ``contract.yaml``. The contract is located beside the imported handler,
so the tests always judge the same source tree they import.
"""

from __future__ import annotations

import inspect
from pathlib import Path
from typing import Any
from uuid import uuid4

import yaml
from omnibase_core.enums import EnumNodeKind
from omnibase_infra.runtime.auto_wiring.handler_wiring import (
    _make_dispatch_callback,
    _make_payload_type_matcher,
)
from omnibase_infra.runtime.auto_wiring.models import ModelHandlerRef
from omnibase_infra.runtime.service_dispatch_result_applier import (
    build_contract_result_applier,
)


class RecordingBus:
    """Records what the result applier publishes, as ``(topic, payload)``."""

    def __init__(self) -> None:
        self.published: list[tuple[str, dict[str, Any]]] = []

    async def publish_envelope(
        self, envelope: Any, topic: str, *, key: bytes | None = None
    ) -> None:
        payload = envelope.payload
        if hasattr(payload, "model_dump"):
            payload = payload.model_dump(mode="json")
        self.published.append((topic, payload))


async def publish_through_runtime(
    handler: Any, kind: EnumNodeKind, topic: str, payload: dict[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    """Run one wire payload through the node and return what it publishes."""
    contract_path = Path(inspect.getfile(type(handler))).parents[1] / "contract.yaml"
    contract = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
    declared = contract["handler_routing"]["handlers"][0]["event_model"]
    event_model = ModelHandlerRef(name=declared["name"], module=declared["module"])

    matcher = _make_payload_type_matcher(event_model)
    assert matcher(payload), (
        "the runtime refused the wire payload: "
        f"{getattr(matcher, 'last_validation_detail', None)}"
    )
    callback = _make_dispatch_callback(handler, event_model, kind, None)
    result = await callback(
        {
            "payload": payload,
            "__bindings": {},
            "__debug_trace": {"topic": topic, "correlation_id": str(uuid4())},
        }
    )
    assert result is not None
    bus = RecordingBus()
    applier = build_contract_result_applier(
        event_bus=bus,
        contract_path=contract_path,
        publish_topics=contract["event_bus"]["publish_topics"],
        terminal_event=contract["terminal_event"],
    )
    await applier.apply(result)
    return bus.published
