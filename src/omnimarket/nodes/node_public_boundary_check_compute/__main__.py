# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_public_boundary_check_compute``: the check's one command."""

import sys

from omnimarket.nodes.node_public_boundary_check_compute.runtime_public_boundary_check import (
    main,
)

if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
