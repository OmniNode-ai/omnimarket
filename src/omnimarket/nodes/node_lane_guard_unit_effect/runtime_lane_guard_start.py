# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A launcher's foreground lane start, admitted against the host's lane cap (OMN-22990).

``python -m omnimarket.nodes.node_lane_guard_unit_effect.runtime_lane_guard_start [--host-name H] run ...``
"""

from omnimarket.nodes.node_lane_guard_unit_effect.handlers.handler_lane_guard_unit import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
