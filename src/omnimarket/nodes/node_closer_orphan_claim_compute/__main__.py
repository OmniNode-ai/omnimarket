# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Judge one fire's open CLAIM for the morning tick: request JSON on stdin, one JSON line on stdout."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import TextIO

from omnimarket.models.closer_orphan_claim.model_closer_orphan_claim import (
    ModelCloserOrphanClaimRequest,
)
from omnimarket.nodes.node_closer_orphan_claim_compute.handlers.handler_closer_orphan_claim import (
    HandlerCloserOrphanClaim,
)


def main(
    argv: Sequence[str] | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Read the request, print the result; a request that does not parse is refused with exit 78."""
    del argv
    source = stdin if stdin is not None else sys.stdin
    sink = stdout if stdout is not None else sys.stdout
    try:
        request = ModelCloserOrphanClaimRequest.model_validate_json(source.read())
    except ValueError as exc:
        sys.stderr.write(f"closer-orphan-claim: REFUSED: {exc}\n")
        return 78
    result = HandlerCloserOrphanClaim().handle(request)
    sink.write(result.model_dump_json() + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
