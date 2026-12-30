# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The daily uv cache tick of a Mac host: the uv_cache class of node_host_retention_effect, and nothing else (OMN-26097).

A Mac host's retention row also declares the pre-commit store and the ended lanes' receipt and run folders. The shared
tick (``runtime_host_retention_tick``) runs those classes with the uv cache, so the uv cache unit, installed as the
shared tick, would have deleted more than the uv cache. This module is the pass of the unit of its own: the plist takes
no arguments, so the class is named here, and the pre-commit store and receipt rules of the row are left declared and
not scheduled by this unit.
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
    return tick_main([*argv, "--class", "uv_cache"], handler)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
