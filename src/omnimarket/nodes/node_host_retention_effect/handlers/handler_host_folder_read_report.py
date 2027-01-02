# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the list-only folder read once and print its answer as one line.

The scheduled tick calls this after its pass. The answer is printed and returned, never handed to anything that removes,
and a failure of the read is itself the printed line.
"""

from __future__ import annotations

import json
import sys
import time
from collections import Counter
from collections.abc import Callable
from typing import TYPE_CHECKING

from omnimarket.nodes.node_host_retention_effect.container.container_host_folder_report import (
    HOST_FOLDER_REPORT_SERVICES,
)
from omnimarket.nodes.node_host_retention_effect.models.model_host_folder_read import (
    ModelHostFolderReadReport,
    ModelHostFolderReadReportRequest,
    ModelHostFolderReadRequest,
    ModelHostFolderReadResult,
)
from omnimarket.nodes.node_host_retention_effect.protocols.protocol_host_folder_read import (
    FOLDER_READ_PROTOCOL,
    ProtocolHostFolderRead,
)

if TYPE_CHECKING:
    from types import SimpleNamespace

    from omnibase_core.container import ModelONEXContainer


def _line_of(result: ModelHostFolderReadResult) -> dict[str, object]:
    """Every unused folder with both sizes, and how many are used, blocked or not seen, and why."""
    results = Counter(folder.result for folder in result.folders)
    not_seen = Counter(f.reason for f in result.folders if f.result == "not_seen")
    return {
        "event": "folder_read",
        "host": result.host,
        "status": result.status,
        "refusals": list(result.refusals),
        "parents": [parent.model_dump() for parent in result.parents],
        "unused": [
            {
                "path": folder.path,
                "bytes_apparent": folder.bytes_apparent,
                "bytes_would_come_back": folder.bytes_would_come_back,
                "scope": folder.scope,
            }
            for folder in result.folders
            if folder.result == "unused"
        ],
        "counts": {
            "unused": results["unused"],
            "used": results["used"],
            "blocked": sum(f.scope == "blocked" for f in result.folders),
            "not_seen": results["not_seen"],
        },
        "not_seen_reasons": dict(sorted(not_seen.items())),
        "blocked_reasons": dict(result.blocked_reasons),
        "processes_not_read": result.processes_not_read,
    }


class HandlerHostFolderReadReport:
    """``handle(request) -> result``: one read, one printed line."""

    def __init__(
        self,
        container: ModelONEXContainer | SimpleNamespace = HOST_FOLDER_REPORT_SERVICES,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._container = container
        self._clock = clock

    @property
    def _folder_read(self) -> ProtocolHostFolderRead:
        reader: ProtocolHostFolderRead = self._container.get_service(
            FOLDER_READ_PROTOCOL
        )
        return reader

    def handle(
        self, request: ModelHostFolderReadReportRequest
    ) -> ModelHostFolderReadReport:
        # The read gets what the pass left of the entry's own time.
        left = request.entry_seconds - (
            (self._clock or time.monotonic)() - request.started
        )
        line: dict[str, object] = {"event": "folder_read", "host": request.host_name}
        if left <= 0:
            line |= {"status": "not_run", "detail": "the pass left no time"}
        else:
            try:
                line = _line_of(
                    self._folder_read.handle(
                        ModelHostFolderReadRequest(
                            host_name=request.host_name, class_budget_seconds=left
                        )
                    )
                )
            except Exception as exc:
                # Any failure of the read leaves the pass as it was.
                line |= {"status": "failed", "detail": f"{type(exc).__name__}: {exc}"}
        sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
        sys.stdout.flush()
        return ModelHostFolderReadReport(line=line)
