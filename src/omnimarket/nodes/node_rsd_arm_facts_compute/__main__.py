# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_rsd_arm_facts_compute``: the producers' one command."""

import sys

from omnimarket.nodes.node_rsd_arm_facts_compute.runtime_rsd_arm_facts import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
