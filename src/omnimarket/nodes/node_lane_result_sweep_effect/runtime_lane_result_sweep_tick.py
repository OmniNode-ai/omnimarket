# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the lane result sweep on a lab host, the unit the host installer renders (OMN-24262).

The entry takes no setting of its own: the installer passes ``--omni-home`` and ``--state-dir`` and nothing
else. The look-back window is the schedule overlay's ``window_seconds`` (the overlay of
node_lane_result_sweep_scheduled_effect), so the sweep reads the window the runtime's own tick reads. The sweep runs
with its receipts route, so each finished lane's open CLAIM is closed on the host that holds its receipt. Exit
codes are the sweep's: 0 completed, 1 failed, 3 a deployment fact is missing (overlay, host name, ledger route).
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from omnimarket.handlers.lane_result_sweep_scheduled_tick import (
    LedgerRouteError,
    NodeOverlayError,
)
from omnimarket.handlers.schedule_gate import ScheduleGate
from omnimarket.nodes.node_lane_result_sweep_effect.runtime_lane_result_sweep import (
    run_sweep,
)
from omnimarket.nodes.node_lane_result_sweep_scheduled_effect.models import (
    ModelLaneResultSweepScheduleOverlay,
)
from omnimarket.nodes.node_reading_writer_effect.protocols import (
    ProtocolLedgerRowSource,
    ProtocolReadingAppender,
)

SCHEDULE_NODE = "node_lane_result_sweep_scheduled_effect"
EXIT_INDETERMINATE = 3


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ledger: ProtocolLedgerRowSource | None = None,
    appender: ProtocolReadingAppender | None = None,
) -> int:
    parser = argparse.ArgumentParser(prog="node_lane_result_sweep_effect.tick")
    parser.add_argument("--omni-home", type=Path)
    parser.add_argument("--state-dir", type=Path)
    arguments = parser.parse_args(argv)
    try:
        schedule = ScheduleGate(
            SCHEDULE_NODE, model=ModelLaneResultSweepScheduleOverlay, environ=environ
        ).declaration()
        if not isinstance(schedule, ModelLaneResultSweepScheduleOverlay):
            raise ValueError(f"{SCHEDULE_NODE}: the overlay has no window_seconds")
        since = clock().astimezone(UTC) - timedelta(seconds=schedule.window_seconds)
        code = run_sweep(since, None, True, environ, ledger=ledger, appender=appender)
    except (NodeOverlayError, LedgerRouteError, ValueError) as exc:
        sys.stderr.write(f"INDETERMINATE {type(exc).__name__}: {exc}\n")
        return EXIT_INDETERMINATE
    if arguments.state_dir is not None:
        arguments.state_dir.mkdir(parents=True, exist_ok=True)
        (arguments.state_dir / "last-run.json").write_text(
            f'{{"exit_code": {code}, "since": "{since.isoformat()}"}}\n',
            encoding="utf-8",
        )
    return code


if __name__ == "__main__":
    raise SystemExit(main())
