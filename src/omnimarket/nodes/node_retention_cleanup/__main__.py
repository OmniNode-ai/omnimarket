# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""CLI entry point for node_retention_cleanup.

Usage:
    python -m omnimarket.nodes.node_retention_cleanup [--dry-run] [--db-url URL]
        [--files [--only NAME ...] [--archive-root DIR]]

``--files`` also retires the contract's file_retention paths on this host.

Outputs JSON to stdout: RetentionCleanupResult model.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
import uuid
from collections.abc import Mapping
from typing import Protocol

import yaml

from omnimarket.handlers.bus_binding.declared_broker_publisher import (
    DeclaredBrokerPublisher,
)
from omnimarket.nodes.node_retention_cleanup.handlers.handler_retention_cleanup import (
    NodeRetentionCleanup,
    RetentionCleanupRequest,
    RetentionCleanupResult,
    terminal_event_topic,
)
from omnimarket.nodes.node_retention_cleanup.models.model_cache_tree_retention import (
    CacheTreeItemResult,
)
from omnimarket.nodes.node_retention_cleanup.models.model_file_retention import (
    FileRetentionItemResult,
)

_log = logging.getLogger(__name__)


class ProtocolAlarmPublisher(Protocol):
    def publish(
        self,
        *,
        topic: str,
        event_type: str,
        payload: Mapping[str, object],
        event_id: str,
        correlation_id: str | None = None,
        partition_key: str | None = None,
    ) -> bool: ...


NODE = "node_retention_cleanup"


def failed_entries(result: RetentionCleanupResult) -> list[dict[str, str]]:
    """Each file or cache-tree entry that failed or was kept as archive_unavailable, by name and status."""
    items: list[FileRetentionItemResult | CacheTreeItemResult] = []
    items.extend(result.files.items if result.files else [])
    items.extend(result.cache_trees.items if result.cache_trees else [])
    return [
        {"name": item.name, "status": item.status}
        for item in items
        if item.status in {"error", "archive_unavailable"}
    ]


def raise_alarm(
    result: RetentionCleanupResult, publisher: ProtocolAlarmPublisher
) -> bool:
    """Put an errored run on the contract's terminal event topic; a refused delivery is said on stderr, never swallowed."""
    entries = failed_entries(result)
    sys.stderr.write(
        "FAILED retention cleanup: "
        + (", ".join(f"{e['name']}={e['status']}" for e in entries) or result.message)
        + "\n"
    )
    try:
        delivered = publisher.publish(
            topic=terminal_event_topic(),
            event_type="retention_cleanup_failed",
            payload={
                "status": result.status.value,
                "message": result.message,
                "failed_entries": entries,
            },
            event_id=str(uuid.uuid4()),
        )
    except (OSError, ValueError, yaml.YAMLError) as exc:
        sys.stderr.write(f"ALARM-UNDELIVERED {type(exc).__name__}: {exc}\n")
        return False
    if not delivered:
        sys.stderr.write("ALARM-UNDELIVERED the bus refused the failure event\n")
    return delivered


def main(publisher: ProtocolAlarmPublisher | None = None) -> None:
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s: %(message)s")

    parser = argparse.ArgumentParser(description="Projection table retention cleanup.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="Estimate rows to delete without executing DELETE statements",
    )
    parser.add_argument(
        "--db-url",
        default="",
        help="PostgreSQL connection URL (default: OMNIDASH_ANALYTICS_DB_URL env var)",
    )
    parser.add_argument(
        "--files",
        action="store_true",
        default=False,
        help="Also retire the contract's file_retention paths on this host",
    )
    parser.add_argument(
        "--only",
        nargs="+",
        default=[],
        help="With --files, run only these file entries (by name)",
    )
    parser.add_argument(
        "--archive-root",
        default="",
        help="Archive tree for archive entries (default: the contract's archive_root_env)",
    )
    args = parser.parse_args()

    db_url = args.db_url or os.environ.get("OMNIDASH_ANALYTICS_DB_URL", "")
    request = RetentionCleanupRequest(
        dry_run=args.dry_run,
        db_url=db_url,
        include_files=args.files,
        file_only=tuple(args.only),
        file_archive_root=args.archive_root,
    )

    handler = NodeRetentionCleanup()
    result = handler.handle(request)

    sys.stdout.write(result.model_dump_json(indent=2) + "\n")

    if result.status.value == "error":
        raise_alarm(result, publisher or DeclaredBrokerPublisher(NODE))
        sys.exit(1)


if __name__ == "__main__":
    main()
