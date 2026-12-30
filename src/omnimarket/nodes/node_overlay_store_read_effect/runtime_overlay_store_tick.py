# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of a host's overlay store reader, the unit the host installer renders.

Refreshes every overlay this host keeps, then writes the fleet record the floor reads when the overlay
names one. The unit passes ``--omni-home`` and ``--state-dir``. The tick exits non-zero when a host has no usable
snapshot, and when a snapshot could not be replaced: the snapshot topic was not read to its end, or the store holds a
newer revision the tick could not take (OMN-28081).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import os
import sys
import threading
import traceback
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from sys import _current_frames as current_frames
from typing import Any

from omnimarket.handlers.floor_projection import publish_envelope
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.models.floor_projection import ModelFloorProjectionEnvelope
from omnimarket.models.overlay_store import ModelOverlayStoreReadOverlay
from omnimarket.nodes.node_overlay_ring_receipt_effect.runtime_overlay_ring_receipt import (
    write_ring_receipts,
)
from omnimarket.nodes.node_overlay_store_read_effect.runtime_overlay_store_read import (
    EXIT_UNREADABLE,
    NODE,
    _contract,
    _snapshot,
    build_handler,
    exit_for,
    fleet,
)

#: The exit status of a tick the watchdog ended, the one a run limit's wrapper uses for a run it ends (124).
EXIT_DEADLINE = 124
WATCHDOG_THREAD = "overlay-store-tick-watchdog"
#: How long the watchdog lets its report of the stuck tick take before it ends the process without it.
REPORT_GRACE_S = 1.0


def tick_deadline_s() -> float:
    """The contract's bound on one tick; past it the process ends and the next tick starts clean."""
    return float(_contract()["descriptor"]["timeout_ms"]) / 1000


def terminate_process(status: int) -> None:
    """End this process now, running no handler and no finalizer: nothing a stuck tick holds can stop it."""
    os._exit(status)


def _report_stuck(deadline_s: float, stuck: int | None) -> None:
    """Say on stderr where the tick's thread stood. A stderr that cannot take the text is why this runs apart."""
    frames = current_frames()
    where = "".join(traceback.format_stack(frames[stuck])) if stuck in frames else ""
    sys.stderr.write(
        f"{NODE}: tick passed its {deadline_s:g} s deadline; ending the process unless the tick returns first\n{where}"
    )
    sys.stderr.flush()


def arm_watchdog(
    deadline_s: float, terminate: Callable[[int], None] = terminate_process
) -> Callable[[], None]:
    """End the process at ``deadline_s`` unless the tick returns first; the returned call disarms it.

    The watchdog is a thread, not the interpreter's own exit timer: that one dumps every thread's
    traceback before it exits, and a dump that does not finish keeps the process alive (measured on a Mac: four hours
    in the dump, no further launchd tick, overlay refresh frozen). Here the report is written by a second thread the
    watchdog waits on for ``REPORT_GRACE_S`` at most, so a stderr that blocks cannot hold the exit, and a report that
    cannot be started or fails does not stop the exit either. A tick that returns while the report is still running
    disarms the watchdog, and the watchdog then leaves the process alone.

    Two limits. A Python thread needs the GIL: a call into C code that holds the GIL for good stops this watchdog too,
    and then only the unit's ``run_timeout_s`` ends the run. And ``main`` disarms in its ``finally``, so a hang after
    ``main`` returns (interpreter teardown, an ``atexit`` handler, a non-daemon thread) is not this watchdog's to end:
    it is bounded by ``run_timeout_s`` alone."""
    disarmed = threading.Event()
    stuck = threading.get_ident()

    def watch() -> None:
        if disarmed.wait(deadline_s):
            return
        try:
            # The report is a courtesy: where it cannot be written, there is nowhere to say so.
            with contextlib.suppress(Exception):
                reporter = threading.Thread(
                    target=_report_stuck, args=(deadline_s, stuck), daemon=True
                )
                reporter.start()
                reporter.join(REPORT_GRACE_S)
        finally:
            # A tick that returned during the grace has disarmed: the process ends on its own, not with 124.
            if not disarmed.is_set():
                terminate(EXIT_DEADLINE)

    threading.Thread(target=watch, name=WATCHDOG_THREAD, daemon=True).start()
    return disarmed.set


def _write_atomically(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    held = path.with_suffix(path.suffix + ".tmp")
    held.write_text(text, encoding="utf-8")
    held.replace(path)


def _held_readings(held: Path) -> dict[str, dict[str, Any]]:
    """The readings the last tick wrote; none when the record is absent or cannot be parsed."""
    try:
        readings = json.loads(held.read_text(encoding="utf-8"))["readings"]
    except (OSError, ValueError, KeyError, TypeError):
        return {}
    return dict(readings) if isinstance(readings, dict) else {}


def _newer(
    held: dict[str, dict[str, Any]], read: Mapping[str, Mapping[str, Any]]
) -> dict[str, dict[str, Any]]:
    """The held readings with each read one laid over it when it is not older."""
    merged = dict(held)
    for key, reading in read.items():
        kept = merged.get(key)
        if kept is None or str(kept.get("read_at", "")) <= str(
            reading.get("read_at", "")
        ):
            merged[key] = dict(reading)
    return merged


def _fleet_record(
    overlay: ModelOverlayStoreReadOverlay,
    env: Mapping[str, str],
    held: Path,
    own: list[dict[str, Any]],
) -> dict[str, Any]:
    """The newest reading of each host on the bus, with this host's own over it.

    The bus is read under this host's own consumer group, so each tick takes up where the last one stopped and
    the readings it finds are laid over the record the last tick wrote. A broker that is down can carry no
    reading, so this host's own says so and the others stay as last read."""
    readings = _held_readings(held)
    host = env.get(overlay.host_name_env, "").strip()
    try:
        answer: dict[str, Any] = asyncio.run(fleet(overlay, env, None, host))
        readings = _newer(readings, answer["readings"])
    except Exception as exc:  # the store down is the case this record exists to show
        sys.stderr.write(f"{NODE}: fleet not read: {type(exc).__name__}: {exc}\n")
    for reading in own:
        readings[f"{reading['host']}:{reading['overlay_id']}"] = reading
    return {"readings": readings}


async def _publish_fleet_projection(
    overlay: ModelOverlayStoreReadOverlay,
    env: Mapping[str, str],
    fleet_record: Mapping[str, Any],
    now: datetime,
) -> None:
    """This host's view of the fleet as a floor projection, stamped with the time this tick stood by it (OMN-23391).

    The floor reads the newest view any host published, so one host's stalled tick leaves the others' views in place and
    the projection ages only when every host's tick has stopped. The overlay accepts the id only on the broker backend."""
    if overlay.fleet_projection_id is None:
        return
    bootstrap = overlay.kafka_bootstrap
    host = env.get(overlay.host_name_env, "").strip()
    async with open_lane_bus(
        bus="kafka",
        lane=None if bootstrap else overlay.bus_lane,
        kafka_bootstrap=bootstrap,
        root=workspace_root(env),
    ) as bus:
        await publish_envelope(
            bus,
            _contract()["fleet_projection"]["topic"],
            ModelFloorProjectionEnvelope(
                projection_id=overlay.fleet_projection_id,
                as_of=now,
                producer=f"{NODE}:{host}",
                payload=dict(fleet_record),
            ),
            size_warning_share=overlay.size_warning_share,
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"{NODE}.tick", description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    env = os.environ
    # A consumer caught mid-join when its broker goes away can retry its coordinator forever, and a unit
    # manager starts no second tick while one runs: measured on a lab host, 18 minutes and counting.
    disarm = arm_watchdog(tick_deadline_s(), terminate_process)
    # A tick run in-process must not leave the process-ending watchdog armed. The disarm in the ``finally`` below also
    # ends the watchdog's cover: a hang after ``main`` returns is bounded only by the unit's ``run_timeout_s``.
    try:
        try:
            # The reader mirrors the store: its own overlay is a bootstrap pointer, read from the file only, and only under a
            # root the unit declares (OMN-26097). The resolver ranks its own snapshot and clone roots ahead of the declared
            # ones, so a lab host's tick read a stale or hand-committed clone's kept list and never the one the unit names.
            overlay = load_structured_overlay(
                NODE, ModelOverlayStoreReadOverlay, env, store=None, declared_only=True
            )
            handler = build_handler(overlay, env)
        except NodeOverlayError as exc:
            sys.stderr.write(f"{NODE}: {exc}\n")
            return EXIT_UNREADABLE
        readings = asyncio.run(handler.refresh_all())
        summary = [reading.model_dump(mode="json") for reading in readings]
        # On the ring host, a snapshot that took a new digest gets its placement probe, lab-run and receipt (OMN-27316).
        asyncio.run(
            write_ring_receipts(
                overlay,
                env,
                _snapshot(overlay),
                env.get(overlay.host_name_env, "").strip(),
                handler.ring_hosts(),
            )
        )
        sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
        if overlay.fleet_record_relpath:
            record = args.registry_root / overlay.fleet_record_relpath
            fleet_record = _fleet_record(overlay, env, record, summary)
            _write_atomically(record, json.dumps(fleet_record, indent=2))
            try:
                asyncio.run(
                    _publish_fleet_projection(
                        overlay, env, fleet_record, datetime.now(UTC)
                    )
                )
            except (
                Exception
            ) as exc:  # the broker down is the case the projection's age shows
                sys.stderr.write(
                    f"{NODE}: fleet projection not published: {type(exc).__name__}: {exc}\n"
                )
        _write_atomically(
            args.state_dir / "last-run.json",
            json.dumps({"ran_at": datetime.now(UTC).isoformat(), "readings": summary}),
        )
        return exit_for(readings)
    finally:
        disarm()


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["main"]
