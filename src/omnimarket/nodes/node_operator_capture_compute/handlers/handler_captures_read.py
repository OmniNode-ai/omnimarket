# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerCapturesRead: every operator capture since T, verbatim, oldest first (OMN-27481, RC.3).

Reads raw ledger rows only (``kind=raw``), joins each prompt id's parts in order and reports a
capture with a missing part as incomplete instead of dropping it. A part delivered twice counts once.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from omnimarket.models.operator_capture import (
    ModelCapture,
    ModelCapturesRead,
    ModelCapturesReadRequest,
)
from omnimarket.nodes.node_operator_capture_compute.handlers.handler_raw_rows import (
    decode_words,
)

_PART = re.compile(r"^(\d+)/(\d+)$")
_TIME = "%Y-%m-%dT%H:%M:%SZ"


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
    return out if {"prompt_id", "part", "said", "words"} <= out.keys() else None


class HandlerCapturesRead:
    def handle(self, request: ModelCapturesReadRequest) -> ModelCapturesRead:
        groups: dict[str, dict[int, dict[str, str]]] = {}
        for row in request.rows:
            cells = parse_raw_row(row)
            match = _PART.match(cells["part"]) if cells else None
            if cells is None or match is None:
                continue
            groups.setdefault(cells["prompt_id"], {}).setdefault(
                int(match.group(1)), cells
            )
        captures: list[ModelCapture] = []
        for prompt_id, parts in groups.items():
            head = parts[min(parts)]
            said = datetime.strptime(head["said"], _TIME).replace(tzinfo=UTC)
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
                    text="".join(
                        decode_words(parts[n]["words"]) for n in sorted(parts)
                    ),
                    parts_expected=expected,
                    parts_found=len(parts),
                    complete=complete,
                )
            )
        captures.sort(key=lambda c: (c.said, c.prompt_id))
        return ModelCapturesRead(captures=tuple(captures))


__all__ = ["HandlerCapturesRead", "parse_raw_row"]
