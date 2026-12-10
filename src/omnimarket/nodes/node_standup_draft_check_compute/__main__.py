# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_standup_draft_check_compute``: check a standup draft read from stdin."""

import sys

from omnimarket.nodes.node_standup_draft_check_compute.runtime_standup_draft_check import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
