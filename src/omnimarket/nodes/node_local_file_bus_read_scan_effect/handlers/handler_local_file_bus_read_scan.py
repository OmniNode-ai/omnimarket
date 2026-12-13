# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Local-file-where-a-bus-read-exists scan (OMN-26316, RULING 2026-12-09T22:06:48Z): the list only shrinks.

Work moves onto the bus so any machine can pick it up. A source file that still reads or writes a local file where a bus
read exists is listed as ``<category> <path>``, for four categories: the work ledger file, the exception queue file, the
lane receipts directory and the dispatch queue file. The committed list (``baseline.txt`` beside the contract) is
shrink-only: a file not on it is refused, a listed file that no longer reads one must leave it, and the list may not grow
past the merge base's copy.

``HandlerLocalFileBusReadScan.handle(request) -> verdict`` is a pure judgement; ``find_local_file_readers`` does the
reading. The marker names are spelled in pieces so this module never matches its own scan.
"""

from __future__ import annotations

import re
from pathlib import Path

from omnimarket.models.model_local_file_bus_read_scan import (
    ModelLocalFileBusReadScanRequest,
    ModelLocalFileBusReadScanVerdict,
)

_CATEGORIES: dict[str, re.Pattern[str]] = {
    "work_ledger": re.compile("ROLLING_WORK_" + "LEDGER|ONEX_LEDGER" + "_PATH"),
    "exception_queue": re.compile(r"exception-queue" + r"\.(?:jsonl|mechanize)"),
    "queue_file": re.compile(
        r"\.onex_state/dispatch" + r"_queue|[\"']dispatch" + r"_queue[\"']"
    ),
    "lane_receipts": re.compile("lane_" + "receipts|lane-" + "receipts"),
}
_SCAN_DIR = "src"
_OWN_NODE = "node_local_file_bus_read_" + "scan"


def _is_scanned(rel: str, name: str) -> bool:
    return (
        "/tests/" not in rel and not name.startswith("test_") and _OWN_NODE not in rel
    )


def find_local_file_readers(root: Path) -> tuple[str, ...]:
    """Sorted ``<category> <path>`` entries of the python files under ``src/`` that name a local file with a bus read."""
    found: list[str] = []
    for path in (root / _SCAN_DIR).rglob("*.py"):
        rel = path.relative_to(root).as_posix()
        if not _is_scanned(rel, path.name):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        found.extend(
            f"{category} {rel}"
            for category, pattern in _CATEGORIES.items()
            if pattern.search(text)
        )
    return tuple(sorted(found))


def read_entries(path: Path) -> tuple[str, ...]:
    """The entries of a baseline file; blank and ``#`` lines are ignored."""
    lines = path.read_text(encoding="utf-8").splitlines()
    return tuple(
        sorted(
            s for s in (line.strip() for line in lines) if s and not s.startswith("#")
        )
    )


class HandlerLocalFileBusReadScan:
    """Judge the entries found against the committed list, which only shrinks."""

    def handle(
        self, request: ModelLocalFileBusReadScanRequest
    ) -> ModelLocalFileBusReadScanVerdict:
        found, baseline = set(request.found), set(request.baseline)
        added = tuple(sorted(found - baseline))
        stale = tuple(sorted(baseline - found))
        raised = (
            tuple(sorted(baseline - set(request.base_baseline)))
            if request.base_baseline is not None
            else ()
        )
        return ModelLocalFileBusReadScanVerdict(
            ok=not (added or stale or raised),
            count=len(found),
            added=added,
            stale=stale,
            raised=raised,
        )
