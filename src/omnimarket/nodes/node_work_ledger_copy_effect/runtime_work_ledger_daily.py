# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_work_ledger_copy_effect.runtime_work_ledger_daily``: one daily snapshot (OMN-27588).

The host installer renders the unit as ``python -m <this module> --omni-home <root> --state-dir <dir>``; a run
dumps the ledger tables to the store host, restores them on a scratch database, compares each table with the
manifest and writes the unit heartbeat ``last-run.json`` into the state directory. The same run then dumps the
settings store and both key stores and compares each restored copy with its manifest.

Exit codes: 0 verified; 1 any other typed outcome (the alert is raised); 3 a deployment fact is missing;
4 the run's STATUS row could not be appended.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from datetime import UTC, datetime

from pydantic import ValidationError

from omnimarket.handlers.adapter_unit_login import unit_login
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.nodes.node_work_ledger_copy_effect.container.container_work_ledger_copy_effect import (
    create_handler_work_ledger_daily,
    create_handler_work_ledger_store_snapshot,
)
from omnimarket.nodes.node_work_ledger_copy_effect.models import ModelDailyRequest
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
        help="load and validate the overlay, run no pass and write nothing",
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
        sys.stdout.write("probe: overlay loaded; no pass run\n")
        return 0
    started = datetime.now(UTC)
    request = ModelDailyRequest(
        run_id=started.strftime("%Y%m%dT%H%M%SZ"), started_at=started
    )
    try:
        result = create_handler_work_ledger_daily(
            overlay, unit_login(overlay.source.dsn_env)
        ).handle(request)
    except CopyStepError as exc:
        sys.stderr.write(f"ALERT REPORT-FAILED {exc}\n")
        write_tick_heartbeat(
            args.state_dir, code=4, line={"status": "report-failed", "detail": str(exc)}
        )
        return 4
    sys.stdout.write(f"{result.outcome.value} run={result.run_id} {result.detail}\n")
    if result.alert:
        sys.stderr.write(
            f"ALERT {result.outcome.value} run={result.run_id}: {'; '.join(result.mismatches) or result.detail}\n"
        )
    # OMN-27588 AC4: the settings store and both key stores, in the same unit; a failed ledger run does not skip them
    try:
        stores = create_handler_work_ledger_store_snapshot(overlay).handle(request)
    except CopyStepError as exc:
        sys.stderr.write(f"ALERT REPORT-FAILED {exc}\n")
        write_tick_heartbeat(
            args.state_dir, code=4, line={"status": "report-failed", "detail": str(exc)}
        )
        return 4
    for store in stores.stores:
        sys.stdout.write(
            f"{store.outcome.value} store={store.store} tables={store.tables} rows={store.rows}\n"
        )
        if not store.ok:
            sys.stderr.write(
                f"ALERT {store.outcome.value} store={store.store} run={stores.run_id}: {store.detail}\n"
            )
    code = 0 if result.ok and stores.ok else 1
    write_tick_heartbeat(
        args.state_dir,
        code=code,
        line={
            "status": result.outcome.value,
            "run": result.run_id,
            "alert": result.alert or stores.alert,
            "differences": len(result.mismatches),
            "stores": {s.store: s.outcome.value for s in stores.stores},
        },
    )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
