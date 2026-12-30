# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Pure assembly of one session's rows into finished turns."""

import json
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid5

from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_message import (
    ModelHermesMessage,
)
from omnimarket.nodes.node_hermes_turn_capture_effect.models.model_hermes_turn_captured import (
    ModelHermesToolCall,
    ModelHermesTurnCaptured,
)


def _tool_calls(
    rows: tuple[ModelHermesMessage, ...],
) -> tuple[ModelHermesToolCall, ...]:
    results = {
        row.tool_call_id: row.content or ""
        for row in rows
        if row.role == "tool" and row.tool_call_id
    }
    calls: list[ModelHermesToolCall] = []
    for row in rows:
        if row.role != "assistant" or not row.tool_calls:
            continue
        for entry in json.loads(row.tool_calls):
            function = entry.get("function") or {}
            keys = (entry.get("id"), entry.get("call_id"))
            calls.append(
                ModelHermesToolCall(
                    name=str(function.get("name") or ""),
                    arguments=str(function.get("arguments") or ""),
                    result=next((results[k] for k in keys if k in results), ""),
                )
            )
    return tuple(calls)


def _is_reply(row: ModelHermesMessage) -> bool:
    return row.role == "assistant" and not row.tool_calls


def assemble_turns(
    rows: tuple[ModelHermesMessage, ...],
    *,
    session_id: str,
    model: str,
    host: str,
) -> tuple[ModelHermesTurnCaptured, ...]:
    """Return the finished turns of one session's rows, given in id order.

    A turn runs from a ``user`` row to the next one. It is finished when a later
    ``user`` row exists, or its last row is an assistant answer with content.
    """
    starts = [index for index, row in enumerate(rows) if row.role == "user"]
    turns: list[ModelHermesTurnCaptured] = []
    for position, start in enumerate(starts):
        followed = position + 1 < len(starts)
        segment = rows[start : starts[position + 1] if followed else len(rows)]
        last = segment[-1]
        if not followed and not (_is_reply(last) and last.content):
            continue
        prompt = segment[0]
        turns.append(
            ModelHermesTurnCaptured(
                event_id=uuid5(
                    NAMESPACE_URL, f"hermes-turn/{host}/{session_id}/{prompt.id}"
                ),
                session_id=session_id,
                host=host,
                prompt_message_id=prompt.id,
                last_message_id=last.id,
                prompt=prompt.content or "",
                reply=next(
                    (r.content or "" for r in reversed(segment) if _is_reply(r)), ""
                ),
                tool_calls=_tool_calls(segment),
                model=model,
                emitted_at=datetime.fromtimestamp(last.timestamp, tz=UTC),
            )
        )
    return tuple(turns)
