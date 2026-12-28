# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_projection_overlay_store``: the store's writer as a process of its own."""

import sys

from omnimarket.nodes.node_projection_overlay_store.runtime_overlay_store_writer import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
