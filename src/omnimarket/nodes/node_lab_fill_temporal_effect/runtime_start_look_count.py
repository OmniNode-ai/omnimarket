# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count a pass's starts against the rows of the start look (OMN-28621). Reads, writes nothing.

``python -m omnimarket.nodes.node_lab_fill_temporal_effect.runtime_start_look_count ROWS_FILE < starts.json``
with ``{"starts": [{"run_id": "...", "lane": "..."}]}`` on standard input.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence
from pathlib import Path

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look_count import (
    HandlerStartLookCount,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_start_look import (
    ModelStartLookCountRequest,
)


def main(argv: Sequence[str], handler: HandlerStartLookCount) -> int:
    (rows_file,) = argv
    path = Path(rows_file)
    request = ModelStartLookCountRequest.model_validate_json(sys.stdin.read())
    lines = path.read_text().splitlines() if path.is_file() else []
    count = handler.handle(request.model_copy(update={"row_lines": tuple(lines)}))
    sys.stdout.write(count.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], HandlerStartLookCount()))
