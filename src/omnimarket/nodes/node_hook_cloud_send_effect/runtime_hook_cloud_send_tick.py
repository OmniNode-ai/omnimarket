# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One tick of the hook cloud sender (OMN-27000), the registry unit ``hook-cloud-send``.

Reads the ``hook_cloud_capture`` settings (store first), keeps the spool's accepting marker as the route
says, then drains the spool until it is empty or the tick's budget is spent. While the door confirms
nothing the tick backs off (doubling from ``backoff_initial_seconds`` up to ``backoff_max_seconds``)
inside its budget and leaves the rest to the next tick. Every record stays on disk until the door
confirms it, so a tick that is killed loses nothing. Writes ``last-run.json`` to the state directory.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.hook_cloud_send.model_hook_cloud_send import (
    EnumHookCloudSendState,
    ModelHookCloudSendOutcome,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    ModelHookCloudCaptureOverlay,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_cloud_spool import (
    CloudSpool,
    default_spool_dir,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_ingest_https import (
    HttpsIngestTransport,
    RefIngestToken,
)
from omnimarket.nodes.node_hook_cloud_send_effect.adapters.adapter_settings_source import (
    HookCloudSettingsSource,
    bootstrap_file_document,
    live_store_document,
)
from omnimarket.nodes.node_hook_cloud_send_effect.handlers.handler_hook_cloud_send import (
    HandlerHookCloudSend,
)

DEFAULT_BUDGET_SECONDS = 250.0
# The launchd wrapper kills the process at 280 s from launch (exit 124, no last-run.json). On a loaded Mac the
# imports and the settings read alone took 150 s (measured 2026-12-09, load 85), so the drain budget, which
# starts after them, outran the kill. The tick also stops starting cycles once this long has passed since launch.
# 250 s leaves one cycle (up to about 20 s at 50 records a post) inside the 280 s kill; a cycle the kill ends loses nothing,
# since a record leaves the spool only on the door's 202 and the door dedups by the shared event id.
DEFAULT_HARD_DEADLINE_SECONDS = 250.0
STATUS_FILENAME = ".status.json"


def _process_create_time() -> float:
    """Wall-clock launch of this process from ``ps`` (``lstart``), which macOS and Linux both print."""
    out = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(os.getpid())],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    ).stdout
    return datetime.strptime(" ".join(out.split()), "%a %b %d %H:%M:%S %Y").timestamp()


def _launch_monotonic() -> float:
    """The monotonic reading of this process's launch, so import and settings time count against the deadline."""
    try:
        age = time.time() - _process_create_time()
    except (OSError, ValueError, subprocess.SubprocessError):
        age = 0.0
    return time.monotonic() - max(age, 0.0)


def write_status(
    spool: CloudSpool,
    settings: ModelHookCloudCaptureOverlay,
    source: str,
    outcome: ModelHookCloudSendOutcome,
) -> None:
    spool.directory.mkdir(parents=True, exist_ok=True)
    status = {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "pid": os.getpid(),
        "route": settings.route.value,
        "settings_source": source,
        "endpoint": settings.endpoint,
        "topic": settings.topic,
        "depth": spool.depth(),
        "outcome": outcome.model_dump(mode="json", exclude={"sent_keys"}),
    }
    tmp = spool.directory / f"{STATUS_FILENAME}.tmp"
    tmp.write_text(json.dumps(status, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(spool.directory / STATUS_FILENAME)


def emit(outcome: ModelHookCloudSendOutcome) -> None:
    line = outcome.model_dump(mode="json")
    line["at"] = datetime.now(UTC).isoformat(timespec="seconds")
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    sys.stdout.flush()


def build(spool_dir: Path) -> tuple[CloudSpool, HandlerHookCloudSend]:
    spool = CloudSpool(spool_dir, cache_listing=True)
    handler = HandlerHookCloudSend(
        spool=spool, transport=HttpsIngestTransport(), token=RefIngestToken()
    )
    return spool, handler


def run_tick(
    spool_dir: Path,
    budget_s: float,
    *,
    hard_deadline: float | None = None,
    source: HookCloudSettingsSource | None = None,
    handler: HandlerHookCloudSend | None = None,
) -> dict[str, object]:
    """The drain budget starts once the settings are read: on a loaded machine the store read and its imports
    took over three minutes (measured 2026-12-07), which a budget started earlier spent before the first cycle."""
    spool = CloudSpool(spool_dir)
    if handler is None:
        spool, handler = build(spool_dir)
    if source is None:
        source = HookCloudSettingsSource(live_store_document, bootstrap_file_document)
    # The store read and the first listing of a spool of hundreds of thousands of records each take tens of seconds
    # (measured 2026-12-21: 33 s and about 40 s on the loaded Mac), so they run side by side, not one after the other.
    warm = threading.Thread(target=spool.depth, daemon=True)
    warm.start()
    settings = source.read()
    warm.join()
    started = time.monotonic()
    totals = {"sent": 0, "parked": 0, "cycles": 0, "retries": 0}
    last_state = EnumHookCloudSendState.IDLE
    backoff = 0.0
    while time.monotonic() - started < budget_s:
        if hard_deadline is not None and time.monotonic() >= hard_deadline:
            break
        outcome = handler.drain_once(settings)
        write_status(spool, settings, source.source, outcome)
        totals["cycles"] += 1
        totals["sent"] += outcome.sent
        totals["parked"] += outcome.parked
        last_state = outcome.state
        if outcome.state in (
            EnumHookCloudSendState.SENT,
            EnumHookCloudSendState.PARTIAL,
        ):
            emit(outcome)
            backoff = 0.0
            continue
        if outcome.state is not EnumHookCloudSendState.RETRY:
            break
        emit(outcome)
        totals["retries"] += 1
        backoff = min(
            settings.backoff_max_seconds,
            max(settings.backoff_initial_seconds, backoff * 2),
        )
        if time.monotonic() - started + backoff >= budget_s or (
            hard_deadline is not None and time.monotonic() + backoff >= hard_deadline
        ):
            break
        time.sleep(backoff)
    return {
        "at": datetime.now(UTC).isoformat(timespec="seconds"),
        "route": settings.route.value,
        "settings_source": source.source,
        "last_state": last_state.value,
        "depth": spool.depth(fresh=True),
        **totals,
    }


def main(argv: list[str] | None = None) -> int:
    launched = _launch_monotonic()
    parser = argparse.ArgumentParser(prog="runtime_hook_cloud_send_tick")
    parser.add_argument("--omni-home", type=Path, default=None)
    parser.add_argument("--state-dir", type=Path, required=True)
    parser.add_argument("--budget-seconds", type=float, default=DEFAULT_BUDGET_SECONDS)
    parser.add_argument(
        "--hard-deadline-seconds", type=float, default=DEFAULT_HARD_DEADLINE_SECONDS
    )
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
        stream=sys.stderr,
    )
    summary = run_tick(
        default_spool_dir(os.environ),
        args.budget_seconds,
        hard_deadline=launched + args.hard_deadline_seconds,
    )
    args.state_dir.mkdir(parents=True, exist_ok=True)
    (args.state_dir / "last-run.json").write_text(
        json.dumps(summary, sort_keys=True) + "\n", encoding="utf-8"
    )
    sys.stdout.write(json.dumps(summary, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
