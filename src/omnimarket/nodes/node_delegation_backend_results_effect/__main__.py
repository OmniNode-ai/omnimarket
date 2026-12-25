# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the per-backend delegation results read (OMN-27910)."""

from omnimarket.nodes.node_delegation_backend_results_effect.runtime_backend_results import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
