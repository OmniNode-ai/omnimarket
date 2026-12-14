# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One pass of the lane host pool snapshot step on its real backend (OMN-23664).

    python -m omnimarket.nodes.node_lane_host_pool_snapshot_effect

Reads the overlay (the file ONEX_POOL_SNAPSHOT_OVERLAY_FILE pins; otherwise
<root>/node_lane_host_pool_snapshot_effect/overlay.yaml under ONEX_SKILL_OVERLAY_ROOTS),
builds the ports from the overlay's routes, and runs one pass: read the four sources,
project the per-host rows, and, when the request writes, store the snapshot and record
and publish the record on the record topic. Each pass that writes a snapshot emits one
chain (start, then success or failure) to the floor's emission journal under the
request's correlation id.

Exit 0: written, or observed (write False). Exit 1: the pass ended in the typed failed
event. Exit 3: the overlay could not be read; nothing was written.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from omnimarket.handlers.emission_sink import ChainEmitter, JsonlEmissionSink
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.nodes.node_friction_rollup_tick_effect.handlers.friction_rollup_tick_io import (
    write_atomic,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.handler_pool_snapshot import (
    HandlerPoolSnapshot,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_budget import (
    run_bounded,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_refusals import (
    OPEN_CLAIMS_UNREAD_PROVENANCE,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_sources import (
    resolve_path,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.handlers.pool_snapshot_wiring import (
    PoolSnapshotPorts,
    build_pool_snapshot_ports,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot import (
    EnumPoolSnapshotStatus,
    ModelPoolSnapshotRequest,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.models.model_pool_snapshot_overlay import (
    OVERLAY_FILE_ENV,
    OVERLAY_ID,
    ModelPoolSnapshotOverlay,
)
from omnimarket.nodes.node_lane_host_pool_snapshot_effect.protocols.protocol_pool_snapshot import (
    ProtocolPoolSnapshotPublisher,
)

NODE = "node_lane_host_pool_snapshot_effect"
PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
OBSERVE_FLAG = "--observe"
EVIDENCE_FILE = "last-run.json"


def process_elapsed_seconds(pid: int | None = None) -> float:
    """Seconds since this process started, read from ``ps`` (whole seconds); 0.0 when it cannot be read.

    The unit's run limit counts from the process start, so the tick budget does too: the interpreter and the imports ate 7 to 15 s of
    the 50 s limit on a loaded host (measured 2026-12-13) before the first read began.
    """
    try:
        found = subprocess.run(
            ["ps", "-o", "etime=", "-p", str(os.getpid() if pid is None else pid)],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    return parse_etime(found.stdout) if found.returncode == 0 else 0.0


def parse_etime(text: str) -> float:
    """``ps`` elapsed time ``[[dd-]hh:]mm:ss`` in seconds; 0.0 for text that is not one."""
    text = text.strip()
    days = 0
    if "-" in text:
        day_part, _, text = text.partition("-")
        if not day_part.isdigit():
            return 0.0
        days = int(day_part)
    fields = text.split(":")
    if not 2 <= len(fields) <= 3 or not all(f.isdigit() for f in fields):
        return 0.0
    seconds = 0
    for field in fields:
        seconds = seconds * 60 + int(field)
    return float(days * 86400 + seconds)


# How long one emission of the chain is waited on: its mirror publishes on the bus and can stall for the whole run limit.
EMISSION_WAIT_SECONDS = 2.0


def _emit(emission: Callable[[], object]) -> None:
    """One chain emission, abandoned when its mirror does not answer in time: the pass's line and heartbeat follow it."""
    run_bounded("emission", emission, wait_seconds=EMISSION_WAIT_SECONDS)


def run_once(
    overlay: ModelPoolSnapshotOverlay,
    *,
    ports: PoolSnapshotPorts | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    write: bool = True,
    publisher: ProtocolPoolSnapshotPublisher | None = None,
    elapsed_before_seconds: float = 0.0,
) -> tuple[int, dict[str, object]]:
    """One pass: the exit code and the line it prints."""
    if ports is None:
        ports = build_pool_snapshot_ports(
            overlay,
            environ=os.environ,
            publisher=publisher,
        )
    request = ModelPoolSnapshotRequest(correlation_id=uuid4(), write=write)
    chain: ChainEmitter | None = None
    if write and overlay.emission_journal is not None:
        chain = ChainEmitter(
            JsonlEmissionSink(resolve_path(overlay.emission_journal)),
            node=NODE,
            piece=overlay.floor_piece,
            correlation_id=request.correlation_id.hex,
            origin="real",
        )
    handler = HandlerPoolSnapshot(
        overlay=overlay,
        advertisement_source=ports.advertisements,
        host_table_source=ports.host_table,
        lanes_source=ports.lanes,
        accounts_source=ports.accounts,
        store=ports.store,
        publisher=ports.publisher,
        clock=now,
        elapsed_before_seconds=elapsed_before_seconds,
    )
    result = handler.handle(request)
    # The snapshot and its record are written by now; the chain's emissions publish on the bus (the emission mirror), which can stall
    # for the whole run limit. They follow the write, so a stalled mirror cannot hold the snapshot back past the fill's age bound.
    if chain is not None:
        _emit(chain.start)
    line: dict[str, object] = {
        "status": result.status.value,
        "correlation_id": str(request.correlation_id),
        "hosts": len(result.record.hosts) if result.record else 0,
        "free_slots_total": result.record.free_slots_total if result.record else 0,
        "hosts_unread": len(result.record.unread_hosts) if result.record else 0,
    }
    if result.record and result.record.unread_hosts:
        line["unread_hosts"] = list(result.record.unread_hosts)
    if result.record and OPEN_CLAIMS_UNREAD_PROVENANCE in result.record.provenance:
        line["open_claims"] = "unread"
        if result.record.open_claims_read_at is not None:
            line["open_claims_read_at"] = result.record.open_claims_read_at.isoformat()
    elif result.record and "last-good-open-claims" in result.record.provenance:
        line["open_claims"] = "last-good"
    if result.status is EnumPoolSnapshotStatus.WRITTEN:
        if chain is not None:
            _emit(
                lambda: chain.success(
                    {
                        "hosts": int(str(line["hosts"])),
                        "free_slots_total": int(str(line["free_slots_total"])),
                    }
                )
            )
        return 0, line
    if result.status is EnumPoolSnapshotStatus.OBSERVED:
        line["read_at"] = result.record.read_at.isoformat() if result.record else ""
        line["rows"] = [
            row.model_dump(mode="json")
            for row in (result.record.hosts if result.record else ())
        ]
        return 0, line
    reason = result.failure_reason.value if result.failure_reason else "failed"
    if chain is not None:
        _emit(lambda: chain.failure(reason, result.failure_detail))
    line.update(failure_reason=reason, detail=result.failure_detail)
    return 1, line


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_lane_host_pool_snapshot_effect.runtime_pool_snapshot",
        description="One pass of the lane host pool snapshot step: read the sources, project the rows, write and publish the snapshot",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay, reading the bus or writing a file",
    )
    parser.add_argument(
        OBSERVE_FLAG,
        action="store_true",
        help="Compute and print the per-host rows, write and publish nothing, still no chain",
    )
    parser.add_argument(
        "--omni-home",
        help="The registry root the installer's unit passes (accepted; the overlay names every path)",
    )
    parser.add_argument(
        "--state-dir",
        help="Where last-run.json, the unit's heartbeat, is written after a pass",
    )
    return parser


def _write_heartbeat(
    state_dir: str | None, code: int, line: dict[str, object], now: datetime
) -> None:
    """Leave last-run.json beside the unit's other state so the install's heartbeat check reads the last pass."""
    if not state_dir:
        return
    Path(state_dir).mkdir(parents=True, exist_ok=True)
    evidence = {
        "status": line.get("status"),
        "exit_code": code,
        "written_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "line": line,
    }
    write_atomic(Path(state_dir) / EVIDENCE_FILE, json.dumps(evidence, indent=2) + "\n")


def main(argv: list[str] | None = None) -> int:
    """--probe exits 0 after one status line, before loading the overlay or running the pass."""
    parser = _parser()
    args = parser.parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return 0
    try:
        overlay = load_structured_overlay(
            OVERLAY_ID, ModelPoolSnapshotOverlay, file_env=OVERLAY_FILE_ENV
        )
        code, line = run_once(
            overlay,
            write=not args.observe,
            elapsed_before_seconds=process_elapsed_seconds(),
        )
    except (NodeOverlayError, ValueError) as exc:
        code, line = 3, {"status": "overlay_refused", "detail": str(exc)}
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    if not args.observe:
        _write_heartbeat(args.state_dir, code, line, datetime.now(UTC))
    return code


__all__: list[str] = ["main", "run_once"]

if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
