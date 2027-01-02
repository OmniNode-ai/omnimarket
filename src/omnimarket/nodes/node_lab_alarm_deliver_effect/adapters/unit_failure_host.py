# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the unit-failure command reads and keeps on its host (OMN-28112).

The run's lines come from the unit's own error log, which the unit file names, and otherwise from the journal under
the run's invocation id. The record is one file in the host drift checker's shape (``host`` and ``open``), so the
owner dispatch reads it as it is, plus ``marks``: each unit log's size at its last end, which is where the next run's
lines start.
"""

from __future__ import annotations

import fcntl
import json
import re
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_lab_alarm_deliver_effect.models.model_unit_failure_alarm import (
    ModelUnitLog,
)

_LOG_SETTING = re.compile(r"^StandardError=(?:append|file|truncate):(\S+)\s*$", re.M)


def _output(argv: list[str], timeout_s: float) -> str:
    """The command's output; empty, with one named line, when it cannot be read."""
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout_s, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"unit-failure-alarm unread {argv[0]}: {type(exc).__name__}\n")
        return ""
    return done.stdout if done.returncode == 0 else ""


class SystemdUnitLog:
    """The lines of one ended run, from the unit's error log or the journal."""

    def __init__(self, timeout_s: float) -> None:
        self._timeout_s = timeout_s

    def read(
        self,
        *,
        unit: str,
        error_log: Path | None,
        invocation_id: str,
        mark: int | None,
        tail_bytes: int,
    ) -> ModelUnitLog:
        path = error_log
        if path is None:
            named = _LOG_SETTING.findall(
                _output(["systemctl", "--user", "cat", unit], self._timeout_s)
            )
            path = Path(named[-1]) if named else None
        if path is not None:
            try:
                with path.open("rb") as handle:
                    size = handle.seek(0, 2)
                    # A log shorter than its mark was rotated: it has no boundary.
                    bounded = mark is not None and mark <= size
                    start = mark if mark is not None and mark <= size else 0
                    handle.seek(max(start, size - tail_bytes))
                    text = handle.read().decode("utf-8", "replace")
                return ModelUnitLog(text=text, bounded=bounded, size=size)
            except OSError as exc:
                sys.stderr.write(
                    f"unit-failure-alarm unread {path}: {type(exc).__name__}\n"
                )
        if not invocation_id:
            return ModelUnitLog(text="", bounded=False, size=None)
        text = _output(
            [
                "journalctl",
                "--user",
                f"_SYSTEMD_INVOCATION_ID={invocation_id}",
                "--output=cat",
                "--no-pager",
            ],
            self._timeout_s,
        )
        return ModelUnitLog(text=text[-tail_bytes:], bounded=True, size=None)


class FileUnitFailureRecord:
    """The host's record, changed under a lock: several units can end at once."""

    def __init__(self, path: Path) -> None:
        self._path = path

    @contextmanager
    def held(self) -> Iterator[dict[str, Any]]:
        """The document; what the block leaves in it is written back when the block ends without an error."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            document = self._load()
            yield document
            scratch = self._path.with_suffix(".tmp")
            scratch.write_text(json.dumps(document), encoding="utf-8")
            scratch.replace(self._path)

    def _load(self) -> dict[str, Any]:
        empty: dict[str, Any] = {"host": "", "open": [], "marks": {}}
        try:
            document = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return empty
        except (OSError, ValueError) as exc:
            document = type(exc).__name__
        if (
            isinstance(document, dict)
            and isinstance(document.get("open"), list)
            and isinstance(document.get("marks"), dict)
        ):
            return document
        sys.stderr.write(
            f"unit-failure-alarm record unreadable, started again: {self._path}\n"
        )
        return empty


__all__ = ["FileUnitFailureRecord", "SystemdUnitLog"]
