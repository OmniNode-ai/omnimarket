# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Queue the host drift checker's open items as lane queue lines, one per cause key per window (OMN-24239).

``python -m omnimarket.nodes.node_host_drift_check_effect.runtime_host_drift_lane_queue --registry-root <dir> [--dry-run]``

Prints one JSON result. Exit 1: the queue's intake refused a line. Exit 69: the state file or the queue store is
unreadable. Exit 78: the settings store holds no valid overlay record of
this node, or does not answer. The overlay is read from the settings store only; no file stands in for it.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from omnimarket.handlers.adapter_drift_state_file import (
    DriftStateUnreadableError,
    FileDriftOpenItems,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.declared_source import (
    resolve_declared_overlay_store,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.process_environment import process_environment
from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue import (
    live_store,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    LaneQueueError,
    parse_line,
)

from .handlers.handler_host_drift_lane_queue import (
    HandlerHostDriftLaneQueue,
    ProtocolDriftLaneQueue,
)
from .models.model_host_drift_lane_queue import (
    ModelDriftQueueOverlay,
    ModelHostDriftLaneQueueRequest,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

NODE_NAME = "node_host_drift_check_effect"
EXIT_REFUSED_LINE = 1
EXIT_UNREADABLE = 69
EXIT_CONFIG = 78


def refusal_of(line: str) -> str:
    """The queue's own intake verdict on a line: empty when it accepts it."""
    try:
        parse_line(line)
    except LaneQueueError as exc:
        return str(exc)
    return ""


def load_overlay(
    env: Mapping[str, str], store: ProtocolOverlayStore | None = None
) -> ModelDriftQueueOverlay:
    """This node's overlay record from the given store, else the one the process declares."""
    if store is None:
        try:
            store = resolve_declared_overlay_store(env)
        except Exception as exc:  # any wiring failure is one fact: no store answered
            raise NodeOverlayError(
                f"{NODE_NAME}: the declared settings store could not be built ({type(exc).__name__})"
            ) from None
    return load_store_setting(NODE_NAME, ModelDriftQueueOverlay, env, store=store)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    queue: ProtocolDriftLaneQueue | None = None,
    settings_store: ProtocolOverlayStore | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry-root", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    env = process_environment() if environ is None else environ
    try:
        overlay = load_overlay(env, settings_store)
    except NodeOverlayError as exc:
        sys.stderr.write(f"drift-lane-queue REFUSED overlay: {exc}\n")
        return EXIT_CONFIG
    try:
        state = FileDriftOpenItems(args.registry_root / overlay.state_path).read()
        if queue is None:
            queue = HandlerFloorFillWorkQueue(
                store=live_store(env),
                now=clock,
                lease_ttl_seconds=overlay.queue.lease_ttl_seconds,
            )
        step = HandlerHostDriftLaneQueue(
            overlay=overlay, queue=queue, refusal_of=refusal_of, clock=clock
        )
        request = ModelHostDriftLaneQueueRequest(state=state, dry_run=args.dry_run)
        result = step.handle(request)
    except NodeOverlayError as exc:
        # The queue's intake reads settings of its own; an absent one is refused the same way as this step's.
        sys.stderr.write(f"drift-lane-queue REFUSED overlay: {exc}\n")
        return EXIT_CONFIG
    except (DriftStateUnreadableError, OSError, ValueError, RuntimeError) as exc:
        sys.stderr.write(f"drift-lane-queue UNREADABLE {type(exc).__name__}: {exc}\n")
        return EXIT_UNREADABLE
    sys.stdout.write(result.model_dump_json() + "\n")
    return EXIT_REFUSED_LINE if result.refused else 0


if __name__ == "__main__":
    sys.exit(main())
