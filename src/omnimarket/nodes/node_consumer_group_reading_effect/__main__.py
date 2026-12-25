# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_consumer_group_reading_effect --bus-lane dev --group <name>``."""

from omnimarket.nodes.node_consumer_group_reading_effect.runtime_group_reading import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
