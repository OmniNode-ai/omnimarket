# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerRawRows: every operator prompt as raw ledger rows, whole (OMN-27481, RC.3).

One logical capture per prompt id, chat included: a head row ``part=1/m`` and continuation rows
``part=n/m``, each at most ``row_cap_chars`` serialized. The words ride in one double-quoted cell
as a JSON string whose pipe is written ``\\u007c``, so a line break, a quote, an equals sign or
a pipe in the prompt neither splits the row nor changes on the way back (``enc=json``).
"""

from __future__ import annotations

import json
from datetime import UTC

from omnimarket.models.operator_capture import ModelRawRows, ModelRawRowsRequest
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_capture_rows import (
    ACTOR,
    STAMP_FORMAT,
    _cell,
)

_WORST_PART = "9999/9999"


def encode_words(text: str) -> str:
    """The text as one ledger cell body (no outer quotes), reversible by ``decode_words``."""
    return json.dumps(text, ensure_ascii=False)[1:-1].replace("|", "\\u007c")


def decode_words(body: str) -> str:
    loaded: object = json.loads(f'"{body}"')
    if not isinstance(loaded, str):
        raise ValueError("raw row words are not a string")
    return loaded


class HandlerRawRows:
    def handle(self, request: ModelRawRowsRequest) -> ModelRawRows:
        utterance = request.utterance
        stamp = request.stamp.strftime(STAMP_FORMAT)

        def render(part: str, body: str) -> str:
            return " | ".join(
                [
                    stamp,
                    "STATUS",
                    f"lane={request.lane}",
                    "kind=raw",
                    f"actor={ACTOR}",
                    f"session={_cell(utterance.session_id)}",
                    f"source={_cell(utterance.source)}",
                    f"capture={utterance.capture_id}",
                    f"said={utterance.captured_at.astimezone(UTC).strftime(STAMP_FORMAT)}",
                    f"prompt_id={request.prompt_id}",
                    f"part={part}",
                    "enc=json",
                    f'"{body}"',
                ]
            )

        budget = request.row_cap_chars - len(render(_WORST_PART, ""))
        chunks: list[list[str]] = [[]]
        used = 0
        for char in utterance.text:
            size = len(encode_words(char))
            if used + size > budget and chunks[-1]:
                chunks.append([])
                used = 0
            chunks[-1].append(char)
            used += size
        total = len(chunks)
        return ModelRawRows(
            rows=tuple(
                render(f"{n}/{total}", encode_words("".join(chunk)))
                for n, chunk in enumerate(chunks, start=1)
            )
        )


__all__ = ["HandlerRawRows", "decode_words", "encode_words"]
