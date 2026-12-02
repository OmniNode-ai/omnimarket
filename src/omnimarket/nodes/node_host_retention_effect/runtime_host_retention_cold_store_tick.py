# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily cold store tick of a host: the cold_store class of node_host_retention_effect, and nothing else.

The unit's plist takes no arguments, so this module is the pass the Mac's cold store agent runs. A host row whose
`cold_store.archive_target` is unset (the drive is not named yet) runs as a dry run that prints per source the count and
bytes it would move; no flag is needed and none turns a real run on.
"""

from __future__ import annotations

import sys

from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    main as tick_main,
)


def main(argv: list[str], handler: HandlerHostRetention | None = None) -> int:
    return tick_main([*argv, "--class", "cold_store"], handler)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
