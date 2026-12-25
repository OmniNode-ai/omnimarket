# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the nightly install canary: ``python -m omnimarket.nodes.node_onex_install_canary_effect --help``."""

from omnimarket.nodes.node_onex_install_canary_effect.runtime_onex_install_canary import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
