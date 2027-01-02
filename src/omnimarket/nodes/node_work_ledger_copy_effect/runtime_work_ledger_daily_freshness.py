# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_copy_effect.runtime_work_ledger_daily_freshness``: the freshness check (OMN-27588, AC1).

The host installer renders the unit as ``python -m <this module> --omni-home <root> --state-dir <dir>``; each tick reads the
store host's verified markers and appends one STATUS row through the daily snapshot's own report path, with ``alert=raised``
when the newest verified copy of the ledger, or of any store in ``LAB_STORES``, is older than the overlay's bound
(26 hours) or missing; an overlay without a ``stores`` part counts for every store. Exit codes: 0 fresh; 1 stale or none verified
(the alert is raised); 3 a deployment fact is missing; 4 the STATUS row could not be appended.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import ValidationError

from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.nodes.node_work_ledger_copy_effect.container.container_work_ledger_copy_effect import (
    create_handler_work_ledger_daily_freshness,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import ModelFreshnessRequest
from omnimarket.nodes.node_work_ledger_copy_effect.overlay import (
    OverlayError,
    load_daily_overlay,
)
from omnimarket.nodes.node_work_ledger_copy_effect.protocols import CopyStepError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--probe",
        action="store_true",
        help="load and validate the overlay, run no check and write nothing",
    )
    add_tick_arguments(parser)
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    try:
        overlay = load_daily_overlay()
    except (OverlayError, ValidationError) as exc:
        detail = f"{type(exc).__name__}: {exc}"
        sys.stderr.write(f"INDETERMINATE: {detail}\n")
        write_tick_heartbeat(
            args.state_dir, code=3, line={"status": "indeterminate", "detail": detail}
        )
        return 3
    if args.probe:
        sys.stdout.write("probe: overlay loaded; no check run\n")
        return 0
    try:
        result = create_handler_work_ledger_daily_freshness(overlay).handle(
            ModelFreshnessRequest(now=datetime.now(UTC))
        )
    except CopyStepError as exc:
        sys.stderr.write(f"ALERT REPORT-FAILED {exc}\n")
        write_tick_heartbeat(
            args.state_dir, code=4, line={"status": "report-failed", "detail": str(exc)}
        )
        return 4
    sys.stdout.write(f"{result.outcome.value} {result.detail}\n")
    if result.alert:
        sys.stderr.write(f"ALERT {result.outcome.value}: {result.detail}\n")
    code = 1 if result.alert else 0
    write_tick_heartbeat(
        args.state_dir,
        code=code,
        line={
            "status": result.outcome.value,
            "newest_verified": result.newest_verified,
            "alert": result.alert,
            "detail": result.detail,
            "stores": {s.store: s.outcome.value for s in result.stores},
        },
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
