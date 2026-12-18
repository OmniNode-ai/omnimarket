# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The tail of a job's own logs, quoted into the job-exit brief for a lane on another host (OMN-27880)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.models.silent_failure_alarm import ModelJobExitEpisode

from .alarm_io import one_line

_LOG_TAIL_LINES = 60


def _log_tails(episode: ModelJobExitEpisode, uid: int) -> str:
    """The last lines of the job's stdout and stderr logs, quoted for a lane on another host."""
    parts: list[str] = []
    for name, raw in (("stdout", episode.stdout_path), ("stderr", episode.stderr_path)):
        if not raw:
            continue
        path = Path(raw)
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            parts.append(
                f"{name} ({path}) could not be read: {one_line(exc, 'unreadable')}\n"
            )
            continue
        tail = "\n".join(lines[-_LOG_TAIL_LINES:])
        parts.append(
            f"{name} ({path}), last {_LOG_TAIL_LINES} lines:\n\n```text\n{tail}\n```\n"
        )
    if not parts:
        return (
            f"launchd names no stdout or stderr path; read `launchctl print "
            f"gui/{uid}/{episode.label}` for the job's paths.\n"
        )
    return "\n".join(parts)
