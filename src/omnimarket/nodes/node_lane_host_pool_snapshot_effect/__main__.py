# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""python -m omnimarket.nodes.node_lane_host_pool_snapshot_effect: one pass on the real backend (OMN-23664)."""

from __future__ import annotations

import os
import sys

from omnimarket.nodes.node_lane_host_pool_snapshot_effect.runtime_pool_snapshot import (
    main,
)

_code = main(sys.argv[1:])
# A read the pass abandoned at its tick budget is still running on a daemon thread, and a pool worker of the accounts read is not a
# daemon: the interpreter would wait for them past the unit's run limit, after the line and the heartbeat are written. The pass is
# done, so the process ends here with what it wrote flushed.
sys.stdout.flush()
sys.stderr.flush()
os._exit(_code)
