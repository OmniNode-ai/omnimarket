# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The fill lock of a launching pass: taking it, recording its holder and reading that record (OMN-27592).

The kernel holds the lock and drops it with the process. The record in the lock file only lets a pass that was refused
say which process holds it, when that pass started and what step it is on.
"""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO, TypeVar, cast

from ..models.model_lab_fill_effect import (
    ModelLabFillLaunchRequest,
    ModelLabFillLaunchResult,
)
from ..models.model_lab_fill_pass_lock import (
    ModelLabFillPassHolder,
    ModelLabFillPassHolderRequest,
)
from ..protocols.protocol_lab_fill_pass_launch import ProtocolLabFillPassLaunch

#: Held by the pass that is launching lanes, beside its briefs.
PASS_LOCK = "launch.lock"

#: The lock file this pass holds and its start, while it holds it.
_HELD: ContextVar[tuple[TextIO, str] | None] = ContextVar(
    "lab_fill_pass_lock", default=None
)


_Launch = TypeVar("_Launch", bound=ProtocolLabFillPassLaunch)


class HandlerLabFillPassLock:
    """Hold the fill lock, name the holder's step and read the holder."""

    def handle(self, request: ModelLabFillPassHolderRequest) -> ModelLabFillPassHolder:
        """The holder's record, and its age at ``request.now``."""
        try:
            path = request.state_dir / PASS_LOCK
            record = json.loads(path.read_text(encoding="utf-8"))
            pid, step = record["pid"], record["step"]
            started = datetime.fromisoformat(record["started_at"])
            age_s = int((request.now - started).total_seconds())
            return ModelLabFillPassHolder(
                recorded=True,
                pid=pid,
                started_at=started,
                age_s=age_s,
                step=step,
                cells=(
                    f"holder_pid={pid} holder_started_at={started:%Y-%m-%dT%H:%M:%SZ}"
                    f" holder_age_s={age_s} holder_step={step}"
                ),
            )
        except (OSError, ValueError, KeyError, TypeError):
            return ModelLabFillPassHolder(recorded=False)

    @contextmanager
    def hold(self, state_dir: Path, started: datetime) -> Iterator[bool]:
        """Whether this is the host's only launching pass, held until it ends.

        A scheduler that loses its worker starts the step again and leaves the first one running: two passes that each
        read a ticket as free would each place a lane on it (OMN-19998).
        """
        state_dir.mkdir(parents=True, exist_ok=True)
        with (state_dir / PASS_LOCK).open("a", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                yield False
                return
            token = _HELD.set((handle, started.astimezone(UTC).isoformat()))
            try:
                self.note("starting")
                yield True
            finally:
                _HELD.reset(token)

    def noting(self, launch: _Launch) -> _Launch:
        """``launch``, naming each lane as the pass's step before it is launched.

        The answer stands in for ``launch`` where only ``handle`` is called, as the tick calls it.
        """
        lock = self

        class _NotedLaunch:
            def handle(
                self, request: ModelLabFillLaunchRequest
            ) -> ModelLabFillLaunchResult:
                lock.note(f"launch:{request.launch.ticket}@{request.launch.host}")
                return launch.handle(request)

        return cast("_Launch", _NotedLaunch())

    def note(self, step: str) -> None:
        """Write the step into the held lock file; nothing outside a held pass."""
        held = _HELD.get()
        if held is None:
            return
        handle, started_at = held
        # Rewritten in place: replacing the file would leave the lock on the old inode.
        handle.seek(0)
        handle.truncate()
        json.dump({"pid": os.getpid(), "started_at": started_at, "step": step}, handle)
        handle.flush()


__all__: list[str] = ["PASS_LOCK", "HandlerLabFillPassLock"]
