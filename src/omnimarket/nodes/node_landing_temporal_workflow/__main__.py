# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the worker, start one pass, or run one step command of the landing pass workflow."""

from omnimarket.nodes.node_landing_temporal_workflow.runtime_landing_temporal import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
