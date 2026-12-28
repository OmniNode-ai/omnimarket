# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_rsd_read_first_effect``: the job's read-first command."""

import sys

from omnimarket.nodes.node_rsd_read_first_effect.runtime_rsd_read_first import main

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
