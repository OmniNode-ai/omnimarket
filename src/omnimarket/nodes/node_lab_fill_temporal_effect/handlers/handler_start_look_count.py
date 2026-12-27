# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Compare the starts a pass made with the rows of the look (OMN-28621).

A start with no readable row is unknown. No start is ever read as clean without a row that says so.
"""

from __future__ import annotations

import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    EnumStartLookAnswer,
    ModelStartLookCount,
    ModelStartLookCountRequest,
    ModelStartLookRow,
)


class HandlerStartLookCount:
    """Starts and stored row lines in, the count of starts by answer out."""

    def handle(self, request: ModelStartLookCountRequest) -> ModelStartLookCount:
        answers: dict[tuple[str, str], EnumStartLookAnswer] = {}
        for line in request.row_lines:
            try:
                row = ModelStartLookRow.model_validate_json(line)
            except ValidationError:
                continue
            if row.run_id is not None:
                answers[(row.run_id, row.lane)] = row.answer
        found = [answers.get((start.run_id, start.lane)) for start in request.starts]
        count = Counter(found)
        return ModelStartLookCount(
            starts=len(request.starts),
            named=count[EnumStartLookAnswer.NAMED],
            not_judged=count[EnumStartLookAnswer.NOT_JUDGED],
            pending=count[EnumStartLookAnswer.PENDING],
            clean=count[EnumStartLookAnswer.CLEAN],
            unknown=tuple(
                start
                for start, answer in zip(request.starts, found, strict=True)
                if answer is None
            ),
        )


def main(argv: Sequence[str], handler: HandlerStartLookCount) -> int:
    (rows_file,) = argv
    path = Path(rows_file)
    request = ModelStartLookCountRequest.model_validate_json(sys.stdin.read())
    lines = path.read_text().splitlines() if path.is_file() else []
    count = handler.handle(request.model_copy(update={"row_lines": tuple(lines)}))
    sys.stdout.write(count.model_dump_json() + "\n")
    return 0


__all__ = ["HandlerStartLookCount", "main"]
