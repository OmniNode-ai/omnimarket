# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The raw ledger rows of an operator prompt: the one encoding and the one join (OMN-27481, RC.3).

One logical capture per prompt id, chat included: a head row ``part=1/m`` and continuation rows
``part=n/m``, each at most ``row_cap_chars`` serialized. The words ride in one double-quoted cell
as a JSON string with the pipe and the line separators JSON leaves unescaped written as ``\\uXXXX``,
so no character of the prompt splits the row or changes on the way back (``enc=json``). The id cell
is ``prompt=``: ``prompt_id=`` is the ledger grammar's own field, paired with ``covers=`` (OMN-18531).

Shared, so the compute node's handlers and the capture store use one source.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime

from omnimarket.models.operator_capture import (
    ModelCapture,
    ModelCapturesRead,
    ModelCapturesReadRequest,
    ModelRawRows,
    ModelRawRowsRequest,
)

STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
ACTOR = "script:handler-capture-process"
_CELL_UNSAFE = re.compile(r"[|\n\r=]")
_WORST_PART = "9999/9999"
# The cell separator, and the line breaks ``str.splitlines`` honours that JSON leaves unescaped.
_SPLITTERS = ("|", "\x85", "\u2028", "\u2029")
_PART = re.compile(r"^(\d+)/(\d+)$")


def clean_cell(value: str) -> str:
    """A value fit for one ``key=value`` cell."""
    return " ".join(_CELL_UNSAFE.sub(" ", value).split())


def encode_words(text: str) -> str:
    """The text as one ledger cell body (no outer quotes), reversible by ``decode_words``."""
    body = json.dumps(text, ensure_ascii=False)[1:-1]
    for char in _SPLITTERS:
        body = body.replace(char, f"\\u{ord(char):04x}")
    return body


def decode_words(body: str) -> str:
    loaded: object = json.loads(f'"{body}"')
    if not isinstance(loaded, str):
        raise ValueError("raw row words are not a string")
    return loaded


def build_raw_rows(request: ModelRawRowsRequest) -> ModelRawRows:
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
                f"session={clean_cell(utterance.session_id)}",
                f"source={clean_cell(utterance.source)}",
                f"capture={utterance.capture_id}",
                f"said={utterance.captured_at.astimezone(UTC).strftime(STAMP_FORMAT)}",
                f"prompt={clean_cell(request.prompt_id)}",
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


def parse_raw_row(row: str) -> dict[str, str] | None:
    """The cells of a raw row (``words`` holds the quoted body), or None for any other row."""
    cells = row.rstrip("\n").split(" | ")
    if len(cells) < 6 or cells[1] != "STATUS" or "kind=raw" not in cells:
        return None
    out: dict[str, str] = {"stamp": cells[0]}
    for cell in cells[2:-1]:
        key, _, value = cell.partition("=")
        out[key] = value
    last = cells[-1]
    if not (last.startswith('"') and last.endswith('"') and len(last) >= 2):
        return None
    out["words"] = last[1:-1]
    return out if {"prompt", "part", "said", "words"} <= out.keys() else None


def read_captures(request: ModelCapturesReadRequest) -> ModelCapturesRead:
    groups: dict[str, dict[int, dict[str, str]]] = {}
    for row in request.rows:
        cells = parse_raw_row(row)
        match = _PART.match(cells["part"]) if cells else None
        if cells is None or match is None:
            continue
        groups.setdefault(cells["prompt"], {}).setdefault(int(match.group(1)), cells)
    captures: list[ModelCapture] = []
    for prompt_id, parts in groups.items():
        head = parts[min(parts)]
        said = datetime.strptime(head["said"], STAMP_FORMAT).replace(tzinfo=UTC)
        if said < request.since:
            continue
        expected = int(_PART.match(head["part"]).group(2))  # type: ignore[union-attr]
        complete = set(parts) == set(range(1, expected + 1))
        captures.append(
            ModelCapture(
                prompt_id=prompt_id,
                capture_id=head.get("capture", ""),
                session_id=head.get("session", "unknown"),
                source=head.get("source", "unknown"),
                said=said,
                text="".join(decode_words(parts[n]["words"]) for n in sorted(parts)),
                parts_expected=expected,
                parts_found=len(parts),
                complete=complete,
            )
        )
    captures.sort(key=lambda c: (c.said, c.prompt_id))
    return ModelCapturesRead(captures=tuple(captures))


__all__ = [
    "ACTOR",
    "STAMP_FORMAT",
    "build_raw_rows",
    "clean_cell",
    "decode_words",
    "encode_words",
    "parse_raw_row",
    "read_captures",
]
