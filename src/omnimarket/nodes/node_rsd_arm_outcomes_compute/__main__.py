# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_rsd_arm_outcomes_compute``: the report's one command."""

import sys

from omnimarket.nodes.node_rsd_arm_outcomes_compute.runtime_rsd_arm_outcomes import (
    main,
)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
