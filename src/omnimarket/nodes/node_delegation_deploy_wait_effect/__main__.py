# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the delegation nightly's deploy wait on this host."""

from omnimarket.nodes.node_delegation_deploy_wait_effect.runtime_deploy_wait import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
