# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_concord_ledger_effect record|check``."""

import sys

from omnimarket.nodes.node_concord_ledger_effect.handlers.handler_concord_ledger import (
    main,
)

if __name__ == "__main__":
    sys.exit(main())
