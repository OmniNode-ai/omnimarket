# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pure verdict compute and the verdict-to-hook-output table (OMN-18531).

The adapter's only decisions live here, as functions of the binding row and the
events: reassemble a chunked reply by content-record id (P15), check its sha256
against the echoed hash, and map the typed action to the hook's output shape by
table lookup.

For the SessionStart recovery row (OMN-27486) a block-ready reply whose text matches its sha256
is injected under the row's marker; anything else is the row's one failure line naming why,
never a partial block. The block is not held to the additive context-package size cap: a
recovery block is normally larger than it, and the client keeps a larger hook output in a file
the session is pointed at.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import TYPE_CHECKING

from pydantic import ValidationError

from omnimarket.models.claude_code_binding import (
    EnumClientVerdictAction,
    EnumSessionRecoveryFailure,
    ModelClientBinding,
    ModelSessionRecoveryClientBinding,
    ModelSessionRecoveryReply,
)
from omnimarket.nodes.node_claude_code_hook_adapter_effect.models import (
    ModelClientVerdict,
    ModelReceiptEvent,
)

if TYPE_CHECKING:
    from pydantic import JsonValue

_PACKAGE_ACTIONS = frozenset(
    {
        EnumClientVerdictAction.INSTALL,
        EnumClientVerdictAction.INJECT,
    }
)


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def reassemble_chunks(
    events: tuple[ModelReceiptEvent, ...], record_id: str
) -> str | None:
    """Join a record's chunks in chunk_index order; None when one is missing, duplicated or disagrees."""
    indexed: list[tuple[int, str]] = []
    totals: set[int] = set()
    for event in events:
        payload = event.payload
        index, total = payload.get("chunk_index"), payload.get("chunk_total")
        if payload.get("record_id") != record_id or index is None:
            continue
        if not isinstance(index, int) or not isinstance(total, int):
            return None
        indexed.append((index, str(payload.get("data", ""))))
        totals.add(total)
    indexed.sort()
    if len(totals) != 1 or [i for i, _ in indexed] != list(range(totals.pop())):
        return None
    return "".join(data for _, data in indexed)


def compute_client_verdict(
    binding: ModelClientBinding, events: tuple[ModelReceiptEvent, ...]
) -> ModelClientVerdict:
    """Fold the awaited events into one verdict; an unverifiable reply is the binding's fallback."""
    fallback = ModelClientVerdict(action=binding.unverified_action)
    verdicts = [e.payload for e in events if "action" in e.payload]
    if not verdicts:
        return fallback
    reply = verdicts[-1]
    try:
        action = EnumClientVerdictAction(str(reply["action"]))
    except ValueError:
        return fallback
    echoed = str(reply.get("package_sha256", ""))
    record_id = reply.get("record_id")
    if isinstance(record_id, str):
        text = reassemble_chunks(events, record_id)
        if text is None or sha256_text(text) != echoed:
            return fallback
    else:
        text = str(reply.get("text", ""))
        if action in _PACKAGE_ACTIONS and sha256_text(text) != echoed:
            return fallback
    return ModelClientVerdict(action=action, text=text, package_sha256=echoed)


def _result(binding: ModelClientBinding, v: ModelClientVerdict) -> dict[str, JsonValue]:
    return {"result": v.text}


def _deny(binding: ModelClientBinding, v: ModelClientVerdict) -> dict[str, JsonValue]:
    return {"deny": v.text}


def _messages(
    binding: ModelClientBinding, v: ModelClientVerdict
) -> dict[str, JsonValue]:
    return {"messages": json.loads(v.text)}


def _additional_context(
    binding: ModelClientBinding, v: ModelClientVerdict
) -> dict[str, JsonValue]:
    return {
        "hookSpecificOutput": {
            "hookEventName": binding.hook_event,
            "additionalContext": v.text,
        }
    }


def _nothing(binding: ModelClientBinding, v: ModelClientVerdict) -> None:
    return None


_OUTPUT_TABLE: dict[
    EnumClientVerdictAction,
    Callable[[ModelClientBinding, ModelClientVerdict], dict[str, JsonValue] | None],
] = {
    EnumClientVerdictAction.ANSWER: _result,
    EnumClientVerdictAction.REFUSE: _deny,
    EnumClientVerdictAction.PROCEED_NATIVE: _nothing,
    EnumClientVerdictAction.INSTALL: _messages,
    EnumClientVerdictAction.NATIVE: _nothing,
    EnumClientVerdictAction.INJECT: _additional_context,
    EnumClientVerdictAction.NONE: _nothing,
}


def hook_output_for(
    binding: ModelClientBinding, verdict: ModelClientVerdict
) -> dict[str, JsonValue] | None:
    """Table lookup: the hook's own output shape for a verdict, or None for no output."""
    return _OUTPUT_TABLE[verdict.action](binding, verdict)


def recovery_failure_verdict(
    binding: ModelSessionRecoveryClientBinding, reason: EnumSessionRecoveryFailure
) -> ModelClientVerdict:
    """Inject the row's failure line with its reason filled in."""
    return ModelClientVerdict(
        action=EnumClientVerdictAction.INJECT,
        text=binding.failure_line.replace("{reason}", reason.value),
    )


def compute_session_recovery_verdict(
    binding: ModelSessionRecoveryClientBinding,
    events: tuple[ModelReceiptEvent, ...],
) -> ModelClientVerdict:
    """The awaited events are (block ready, failed); the last one received decides."""
    if not events:
        return recovery_failure_verdict(binding, EnumSessionRecoveryFailure.TIMEOUT)
    reply = events[-1]
    if reply.topic != binding.awaited_events[0]:
        return recovery_failure_verdict(
            binding, EnumSessionRecoveryFailure.ORCHESTRATOR_FAILED
        )
    try:
        ready = ModelSessionRecoveryReply.model_validate(reply.payload)
    except ValidationError:
        return recovery_failure_verdict(
            binding, EnumSessionRecoveryFailure.ORCHESTRATOR_FAILED
        )
    if sha256_text(ready.block_text) != ready.block_sha256:
        return recovery_failure_verdict(
            binding, EnumSessionRecoveryFailure.HASH_MISMATCH
        )
    return ModelClientVerdict(
        action=EnumClientVerdictAction.INJECT,
        text=f"{binding.block_marker}\n{ready.block_text}",
        package_sha256=ready.block_sha256,
    )
