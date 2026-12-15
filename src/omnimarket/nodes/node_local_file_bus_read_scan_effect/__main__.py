# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_local_file_bus_read_scan_effect`` runs the scan's command line."""

import sys

from omnimarket.nodes.node_local_file_bus_read_scan_effect.runtime_local_file_bus_read_scan import (
    main,
)

sys.exit(main())
