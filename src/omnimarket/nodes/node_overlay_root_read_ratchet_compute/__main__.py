# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_overlay_root_read_ratchet_compute``: the ratchet's one command."""

import sys

from omnimarket.nodes.node_overlay_root_read_ratchet_compute.runtime_overlay_root_read_ratchet import (
    main,
)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
