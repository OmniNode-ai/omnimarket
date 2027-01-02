# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_lab_disk_watermark_effect.runtime_host_disk_evict`` (OMN-28939).

The serve process of one host's evict command: names the evict handler, the folder checks and the overlay reading that
``HandlerHostDiskEvictCommand.main`` wires and runs.
"""

from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict import (
    HandlerHostDiskEvict,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_host_disk_evict_command import (
    HandlerHostDiskEvictCommand,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.handlers.handler_lab_disk_watermark import (
    HandlerLabDiskWatermark,
    host_row,
    load_overlay,
)

if __name__ == "__main__":
    raise SystemExit(
        HandlerHostDiskEvictCommand.main(
            evict_of=HandlerHostDiskEvict,
            checks_of=HandlerLabDiskWatermark,
            overlay_of=load_overlay,
            row_of=host_row,
        )
    )
