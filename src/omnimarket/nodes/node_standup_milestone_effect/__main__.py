# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_standup_milestone_effect``: read the milestone a standup leads with."""

import sys

from omnimarket.nodes.node_standup_milestone_effect.runtime_standup_milestone import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
