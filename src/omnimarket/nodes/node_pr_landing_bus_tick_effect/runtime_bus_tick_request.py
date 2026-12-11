# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick that asks for one landing tick (OMN-27144).

The host installer renders every registry unit as ``python -m <module> --omni-home <root> --state-dir <dir>`` and has no
per-unit extra argument, so the unit that produces the request runs this module: it is ``runtime_bus_tick`` with
``--request`` fixed. It publishes one request for a tick of the overlay's scope and serves nothing; the pass unit on each
capable host reads the request and the lease picks the host that serves it. ``--probe`` exits 0 with one status line.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from omnimarket.nodes.node_pr_landing_bus_tick_effect import runtime_bus_tick

REQUESTED_BY = "landing-bus-tick-request-unit"


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    return runtime_bus_tick.main(
        ["--request", "--requested-by", REQUESTED_BY, *arguments]
    )


if __name__ == "__main__":
    raise SystemExit(main())
