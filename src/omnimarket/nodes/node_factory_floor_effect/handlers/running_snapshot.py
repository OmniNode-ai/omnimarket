# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the optional count and its evidence as one bounded child of the record step."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
from contextlib import suppress
from datetime import datetime
from typing import Protocol, runtime_checkable

from pydantic import ValidationError

from omnimarket.models.model_merged_running_count import ModelMergedRunningSnapshot


@runtime_checkable
class ProtocolRunningSnapshotReader(Protocol):
    """Read one generation or report why the snapshot is unavailable."""

    def read_snapshot(
        self, now: datetime, timeout_seconds: int
    ) -> ModelMergedRunningSnapshot: ...


def snapshot_command(now: datetime) -> list[str]:
    return [
        sys.executable,
        "-m",
        "omnimarket.nodes.node_merged_running_count_effect",
        "--snapshot",
        "--now",
        now.isoformat(),
    ]


class RunningSnapshotReader:
    """Never let an optional multi-page ledger query outlive its budget."""

    def read_snapshot(
        self, now: datetime, timeout_seconds: int
    ) -> ModelMergedRunningSnapshot:
        # A Future timeout still waits for a blocked thread at interpreter shutdown.
        # Own the process group so the reader's git and ssh children end too.
        with subprocess.Popen(
            snapshot_command(now),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        ) as child:
            try:
                stdout, _ = child.communicate(timeout=timeout_seconds)
            except subprocess.TimeoutExpired:
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                child.wait()
                raise RuntimeError(
                    f"running snapshot timed out after {timeout_seconds}s"
                ) from None
            if child.returncode:
                raise RuntimeError(f"running snapshot failed (exit {child.returncode})")
        try:
            snapshot = ModelMergedRunningSnapshot.model_validate_json(stdout)
        except ValidationError:
            # Validation messages can contain raw ledger data.
            raise RuntimeError("invalid running snapshot") from None
        if snapshot.count.generated_at != now:
            raise RuntimeError("running snapshot timestamp does not match this refresh")
        return snapshot
