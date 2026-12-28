# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the read-only file tools did during one model call.

The two readers for the receipt moved here unchanged from
``port_local_delegation_dispatch`` with OMN-28676.
"""

from __future__ import annotations

from typing import Any

from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallResult,
)


def file_tool_calls_summary(result: ModelLlmDelegationCallResult) -> str | None:
    """OMN-19998: the receipt line naming each read-only file tool call and its outcome."""
    if not result.file_tool_calls:
        return None
    return "file tools: " + "; ".join(
        f"{c['name']}({c['arguments'].get('path', '')}) "
        + ("ok" if c["ok"] else f"refused: {c['error']}")
        for c in result.file_tool_calls
    )


def file_tool_attempt_fields(result: ModelLlmDelegationCallResult) -> dict[str, Any]:
    """OMN-26043: the POSTs a rung sent and each read-only file tool call it made.

    ``inference_posts`` is the number of chat-completion POSTs the call sent, so
    a reader of the receipt can account for a second POST that is a tool round
    and tell it from a call nothing recorded. A result that sent none adds no
    key: absent is "not measured", never a zero to compare against.
    """
    if not result.inference_posts:
        return {}
    return {
        "inference_posts": result.inference_posts,
        "file_tool_calls": [
            {
                "name": str(call.get("name", "")),
                "path": (call.get("arguments") or {}).get("path"),
                "ok": bool(call.get("ok")),
                "error": call.get("error"),
            }
            for call in result.file_tool_calls
        ],
    }


class HandlerFilesRead:
    """The files one model call was shown."""

    def handle(self, result: ModelLlmDelegationCallResult) -> tuple[str, ...]:
        """OMN-28676: the text of each file the model was shown, for the number check.

        It is the text as shown, never read again. A folder listing and a refused
        read are not files that were read.
        """
        return tuple(
            call["result"]
            for call in result.file_tool_calls
            if call.get("ok") and call.get("name") == "read_file"
        )


__all__ = ["HandlerFilesRead", "file_tool_attempt_fields", "file_tool_calls_summary"]
