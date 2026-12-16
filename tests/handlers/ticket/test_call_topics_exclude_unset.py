# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27662 -- the ticket CLI sends only the fields its caller set.

``ScmBusCaller.call_topics`` dumped every defaulted field, so a consumer image
older than the one that added ``criterion_label`` and ``criterion_line`` to the
ticket request (``extra="forbid"``) refused every ticket operation, reads included.
"""

from __future__ import annotations

import json
from typing import Any, cast
from uuid import UUID

import pytest
from omnibase_infra.event_bus.event_bus_inmemory import EventBusInmemory
from pydantic import BaseModel, ConfigDict, create_model

from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.models.model_ticket_io import ModelCreateTicketRequest
from omnimarket.models.scm.model_scm_command import ModelScmTopics
from omnimarket.models.ticket_write_io import ModelTicketWriteRequest

pytestmark = pytest.mark.unit

_CORRELATION = UUID("6f0c7a52-2a53-4d6e-9d6b-0b7f4b1f2a11")
_TOPICS = ModelScmTopics(
    command="onex.cmd.test.ticket.v1",
    success="onex.evt.test.ticket-completed.v1",
    failure="onex.evt.test.ticket-failed.v1",
)
#: Fields the ticket request gained after the pinned consumer image was built.
_ADDED_AFTER_PIN = {"criterion_label", "criterion_line"}
_WRITE_ENVELOPE = {
    "correlation_id": (UUID, ...),
    "idempotency_key": (str, ...),
    "requested_by_lane": (str, ...),
    "requested_by_run": (str | None, None),
}
#: The consumer's request model before the two criterion fields existed: the
#: ticket request's own fields minus them, plus the write envelope, extra=forbid.
_PRE_CRITERION_FIELDS: dict[str, Any] = {
    name: (info.annotation, info)
    for name, info in ModelCreateTicketRequest.model_fields.items()
    if name not in _ADDED_AFTER_PIN
}
PreCriterionRequest: type[BaseModel] = create_model(
    "PreCriterionRequest",
    __config__=ConfigDict(extra="forbid"),
    **{**_PRE_CRITERION_FIELDS, **_WRITE_ENVELOPE},
)


class _RecordingBus(EventBusInmemory):
    """The in-memory infra bus, noting what is published; nothing ever answers."""

    def __init__(self) -> None:
        super().__init__(environment="local", group="exclude-unset-test")
        self.published: list[tuple[str, bytes]] = []
        cast(Any, self).publish = self._record

    async def _record(
        self, topic: str, key: bytes | None, value: bytes, *a: Any, **k: Any
    ) -> None:
        self.published.append((topic, value))

    def payload(self) -> dict[str, Any]:
        (topic, value), *_ = self.published
        assert topic == _TOPICS.command
        envelope = json.loads(value)
        payload = envelope["payload"]
        assert isinstance(payload, dict)
        return payload


def _read_request() -> ModelTicketWriteRequest:
    return ModelTicketWriteRequest.model_validate(
        {
            "operation": "read",
            "ticket_id": "OMN-27662",
            "requested_by_lane": "test-lane",
            "idempotency_key": "key-1",
            "correlation_id": _CORRELATION,
        }
    )


async def _send(request: ModelTicketWriteRequest, **kwargs: Any) -> dict[str, Any]:
    bus = _RecordingBus()
    with pytest.raises(TimeoutError):
        await ScmBusCaller(cast(Any, bus)).call_topics(
            topics=_TOPICS,
            request=request,
            correlation_id=_CORRELATION,
            timeout_s=0.05,
            **kwargs,
        )
    return bus.payload()


@pytest.mark.asyncio
async def test_exclude_unset_read_payload_holds_exactly_the_set_keys() -> None:
    payload = await _send(_read_request(), exclude_unset=True)
    assert set(payload) == {
        "operation",
        "ticket_id",
        "requested_by_lane",
        "idempotency_key",
        "correlation_id",
    }
    assert not _ADDED_AFTER_PIN & set(payload)
    # A consumer built before the criterion fields refuses extras; this one must pass.
    PreCriterionRequest.model_validate(payload)


@pytest.mark.asyncio
async def test_pinned_pre_criterion_model_refuses_a_defaulted_dump() -> None:
    """Positive control: the pinned model does refuse what the old caller sent."""
    full = _read_request().model_dump(mode="json")
    assert set(full) >= _ADDED_AFTER_PIN
    with pytest.raises(ValueError, match="criterion_label"):
        PreCriterionRequest.model_validate(full)


@pytest.mark.asyncio
async def test_default_call_still_sends_every_field_scm_callers_sent() -> None:
    request = _read_request()
    payload = await _send(request)
    assert payload == request.model_dump(mode="json")
    assert set(payload) >= _ADDED_AFTER_PIN
