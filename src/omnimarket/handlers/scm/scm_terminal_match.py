# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pick the payload out of a terminal event and say whether it names a command."""

from __future__ import annotations

import json
import uuid

from omnimarket.delegated_test_loop.lab_run_bus import ProtocolBusMessage
from omnimarket.lab_work.bus import _uuid_or_none
from omnimarket.models.scm import ModelScmBusReceipt, ModelScmTerminal, ModelScmTopics


def terminal_payload(
    raw: dict[str, object],
    envelope_id: uuid.UUID,
    correlation_id: uuid.UUID,
    *,
    require_consistent_identity: bool = False,
) -> dict[str, object] | None:
    """The payload of ``raw`` when it names the command, else ``None``.

    An event published with no envelope (the landing tick orchestrator's answers)
    is its own payload.
    """
    payload = raw.get("payload")
    if isinstance(payload, dict):
        body = payload
    elif "payload" not in raw and "envelope_id" not in raw:
        body = raw
    else:
        body = {}
    # Some publishers send a bare payload, others add an envelope.
    # For ticket writes, every supplied identity must agree with the command.
    if require_consistent_identity:
        for actual, expected in (
            (raw.get("parent_envelope_id"), envelope_id),
            (raw.get("correlation_id"), correlation_id),
            (body.get("correlation_id"), correlation_id),
        ):
            if actual is not None and _uuid_or_none(actual) != expected:
                return None
    names_it = (
        _uuid_or_none(raw.get("parent_envelope_id")) == envelope_id
        or _uuid_or_none(raw.get("correlation_id")) == correlation_id
        or _uuid_or_none(body.get("correlation_id")) == correlation_id
    )
    return body if names_it else None


def matched_terminal(
    message: ProtocolBusMessage,
    *,
    topic: str,
    topics: ModelScmTopics,
    envelope_id: uuid.UUID,
    correlation_id: uuid.UUID,
    require_consistent_identity: bool,
) -> ModelScmTerminal | None:
    """Build the receipt from the same record whose identity matched the command."""
    try:
        raw = json.loads(message.value)
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict):
        return None
    body = terminal_payload(
        raw,
        envelope_id,
        correlation_id,
        require_consistent_identity=require_consistent_identity,
    )
    if body is None:
        return None
    partition = getattr(message, "partition", None)
    offset = getattr(message, "offset", None)
    return ModelScmTerminal(
        receipt=ModelScmBusReceipt(
            correlation_id=correlation_id,
            command_topic=topics.command,
            command_envelope_id=envelope_id,
            terminal_topic=topic,
            terminal_envelope_id=_uuid_or_none(raw.get("envelope_id")),
            terminal_partition=partition if isinstance(partition, int) else None,
            terminal_offset=str(offset) if offset is not None else None,
        ),
        failed=topic == topics.failure,
        payload=body,
    )
