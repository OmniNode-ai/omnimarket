# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex-prrp-snapshot-publish: the timer's command; prints one summary line, an ALARM on failure.

The target hosts are the rows of the declared lab host table (the ``lab_hosts`` overlay), read by the handler the
container builds (OMN-23396); no flag or file names a host, so the request carries none.
"""

from __future__ import annotations

import sys
from collections.abc import Sequence

from .container import container_prrp_snapshot_publish_effect as container
from .handlers.handler_prrp_snapshot_fetch import fetch_main
from .handlers.handler_prrp_snapshot_publish import publish_main


def main(argv: Sequence[str] | None = None) -> int:
    args_in = list(sys.argv[1:] if argv is None else argv)
    if args_in[:1] == ["fetch"]:
        return fetch_main(args_in[1:], container.build_handler_prrp_snapshot_fetch())
    return publish_main(args_in, container.build_handler_prrp_snapshot_publish())


if __name__ == "__main__":
    raise SystemExit(main())
