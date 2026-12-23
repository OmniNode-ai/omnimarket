# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_host_installer_needrestart_units < request.json``: run one request."""

from omnimarket.nodes.node_host_installer_needrestart_units.runtime_needrestart_units import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
