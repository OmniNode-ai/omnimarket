# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_outbox_sender_ensure_effect``: one ensure pass, its result on stdout."""

from omnimarket.nodes.node_outbox_sender_ensure_effect.runtime_outbox_sender_ensure import (
    main,
)

if __name__ == "__main__":
    raise SystemExit(main())
