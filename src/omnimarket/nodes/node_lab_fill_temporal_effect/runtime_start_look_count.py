# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Count a pass's starts against the rows of the start look (OMN-28621). Reads, writes nothing.

``python -m omnimarket.nodes.node_lab_fill_temporal_effect.runtime_start_look_count ROWS_FILE < starts.json``
with ``{"starts": [{"run_id": "...", "lane": "..."}]}`` on standard input.
"""

from __future__ import annotations

import sys

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.handler_start_look_count import (
    HandlerStartLookCount,
    main,
)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], HandlerStartLookCount()))
