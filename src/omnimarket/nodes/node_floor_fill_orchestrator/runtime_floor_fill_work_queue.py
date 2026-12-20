# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_work_queue <verb>``.

* ``import --file <path> [--not-before <time with a UTC offset>]``: move a queue file (one work key per line) into the shared store. Repeating it adds nothing.
* ``pending``: print the keys queued and not yet placed.

Each prints one JSON line. The store is the fill's own: the live profile's table, bound from the overlay roots exactly as
the fill's runtime entry binds it (``--profile live``); a test passes its own store. Exit 2: the file or the store is
unreadable.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from omnimarket.nodes.node_floor_fill_orchestrator.handlers.handler_floor_fill_work_queue import (
    HandlerFloorFillWorkQueue,
)
from omnimarket.nodes.node_floor_fill_orchestrator.models.model_floor_fill_live_settings import (
    LIVE_OVERLAY_SECTION,
    load_floor_fill_live_settings,
)
from omnimarket.nodes.node_floor_fill_orchestrator.orchestration.ports import (
    ProtocolFloorStateStore,
)

LEASE_TTL_SECONDS = 600
EXIT_UNREADABLE = 2


def _declared_value(declared: Mapping[str, str], name: str) -> str:
    """Return the value the process declared under ``name``, or an empty string."""
    return declared.get(name, "")


def live_store(declared: Mapping[str, str]) -> ProtocolFloorStateStore:
    from omnimarket.nodes.node_floor_fill_orchestrator.container.container_live import (
        build_live_store,
    )
    from omnimarket.nodes.node_floor_fill_orchestrator.runtime_floor_fill_orchestrator import (
        overlay_from_roots,
        read_env_file_value,
    )

    overlay = overlay_from_roots()
    if not isinstance(overlay, dict):
        raise ValueError("overlay:unreadable")
    settings = load_floor_fill_live_settings(overlay.get(LIVE_OVERLAY_SECTION, {}))
    dsn = _declared_value(declared, settings.store_dsn_env)
    if not dsn and settings.store_dsn_env_file:
        dsn = read_env_file_value(settings.store_dsn_env_file, settings.store_dsn_env)
    if not dsn:
        raise ValueError(f"store-dsn-unset:{settings.store_dsn_env}")
    return build_live_store(settings, dsn=dsn)


def parse_not_before(text: str) -> datetime:
    """Read ``--not-before``; the handler refuses a time with no UTC offset."""
    try:
        return datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not_before-unreadable: {text!r}") from exc


def main(
    argv: Sequence[str] | None = None,
    *,
    store: ProtocolFloorStateStore | None = None,
    declared: Mapping[str, str] | None = None,
) -> int:
    """Run one verb. ``declared`` is the settings the caller injects; the DSN env file the overlay names backs it."""
    parser = argparse.ArgumentParser(prog="floor-fill-work-queue")
    sub = parser.add_subparsers(dest="verb", required=True)
    importer = sub.add_parser("import")
    importer.add_argument("--file", required=True)
    importer.add_argument("--not-before", type=parse_not_before)
    sub.add_parser("pending")
    args = parser.parse_args(argv)
    try:
        bound = store if store is not None else live_store(declared or {})
        queue = HandlerFloorFillWorkQueue(
            store=bound,
            now=lambda: datetime.now(UTC),
            lease_ttl_seconds=LEASE_TTL_SECONDS,
        )
        if args.verb == "import":
            answer: dict[str, object] = {
                "command": "import",
                "added": queue.import_file(args.file, not_before=args.not_before),
            }
        else:
            answer = {"command": "pending", "items": list(queue.pending())}
    except Exception as error:
        sys.stderr.write(
            f"UNKNOWN work-queue:unreadable:{type(error).__name__}: {error}\n"
        )
        return EXIT_UNREADABLE
    sys.stdout.write(json.dumps(answer) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
