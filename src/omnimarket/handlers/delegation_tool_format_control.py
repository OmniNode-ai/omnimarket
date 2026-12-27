# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model server that refused an answer because it was an unwanted tool call.

A local model can write a tool call although the request declares no tools. Its
server then cannot parse the output against the tool format of the model and
answers HTTP 500, so the attempt returns no text at all (OMN-18925). This module
holds the request-shaping side of that: recognising the answer and saying, on a
second request to the same model, that no tools exist.
"""

from __future__ import annotations

import re

_UNEXPECTED_TOOL_FORMAT_PATTERN = re.compile(
    r"does not match the expected [\w-]+ format", re.IGNORECASE
)

#: Added to the system prompt of the one request that asks again.
NO_TOOLS_NOTE = (
    "No tools exist in this request. Do not write a tool call or any tool-call "
    "markup. Your whole answer is plain text. Where the instructions ask for a "
    "JSON object, write it as plain text."
)


def is_unexpected_tool_format_answer(status_code: int, body: str) -> bool:
    """Whether a provider answer is the server refusing an unexpected tool format."""
    return status_code == 500 and bool(_UNEXPECTED_TOOL_FORMAT_PATTERN.search(body))


def with_no_tools_note(system_prompt: str) -> str:
    """The system prompt with the no-tools note after a blank line."""
    if not system_prompt.strip():
        return NO_TOOLS_NOTE
    return f"{system_prompt}\n\n{NO_TOOLS_NOTE}"


__all__ = [
    "NO_TOOLS_NOTE",
    "is_unexpected_tool_format_answer",
    "with_no_tools_note",
]
