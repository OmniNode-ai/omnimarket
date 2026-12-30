# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The lease store and detached starter of a pool host (OMN-27680).

Writes the controller's ``workers/<lease id>/`` layout (brief.json, lease.json, worker.log) and starts the worker in
its own session, so it outlives the landing pass. The lease root and the worker command come from whoever builds the
adapter, never from a bus command. Nothing wires it by default: while the controller still runs, a second starter would
start a second worker for the same lease.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_pr_landing_worker_lease_effect.models.model_worker_lease import (
    ModelStartRecord,
)


class DetachedWorkerStarter:
    """Implements ProtocolWorkerLeaseStore and ProtocolDetachedStarter on the host it runs on."""

    def __init__(self, lease_root: Path, worker_argv: Sequence[str]) -> None:
        self._root = lease_root
        self._argv = list(worker_argv)

    def _directory(self, lease_id: int) -> Path:
        directory = self._root / "workers" / f"{lease_id:06d}"
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def write_brief(self, lease_id: int, brief: dict[str, Any]) -> None:
        (self._directory(lease_id) / "brief.json").write_text(
            json.dumps(brief), encoding="utf-8"
        )

    def find_resume_patch(
        self, short: str, head_sha: str, lease_id: int
    ) -> dict[str, Any] | None:
        return None

    def write_rebuild_receipt(self, key: str, receipt: dict[str, Any]) -> None:
        directory = self._root / "rebuild_receipts"
        directory.mkdir(parents=True, exist_ok=True)
        name = "".join(c if c.isalnum() or c in "-_" else "_" for c in key)
        (directory / f"{name}.json").write_text(json.dumps(receipt), encoding="utf-8")

    def start(self, lease_id: int, subject: str) -> ModelStartRecord:
        directory = self._directory(lease_id)
        argv = [*self._argv, "--lease-dir", str(directory)]
        lease: dict[str, Any] = {
            "lease_id": lease_id,
            "pr": subject,
            "argv": argv,
            "cwd": str(directory),
            "pid": None,
        }
        lease_path = directory / "lease.json"
        # The lease is written before the start, so a pass that dies in between leaves a record.
        lease_path.write_text(json.dumps(lease), encoding="utf-8")
        try:
            with (directory / "worker.log").open("ab") as log:
                process = subprocess.Popen(
                    argv,
                    cwd=directory,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            return ModelStartRecord(spawn_error=str(exc))
        lease["pid"] = process.pid
        lease_path.write_text(json.dumps(lease), encoding="utf-8")
        return ModelStartRecord(pid=process.pid)
