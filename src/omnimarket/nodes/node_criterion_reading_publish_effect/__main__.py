# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_criterion_reading_publish_effect < reading.json``."""

import sys

from omnimarket.nodes.node_criterion_reading_publish_effect.runtime_criterion_reading_publish import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
