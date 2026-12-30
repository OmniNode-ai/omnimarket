# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_morning_tick_verdict_effect``."""

import sys

from omnimarket.nodes.node_morning_tick_verdict_effect.runtime_morning_tick_verdict import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
