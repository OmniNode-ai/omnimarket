# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader the filler injects: one call fetches one job's log into the cache."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol, runtime_checkable

from omnimarket.models.model_github_gateway_io import ModelJobLogTailResult


class JobLogCacheMissError(Exception):
    """A cache-only probe found no cached log for the job."""


class JobLogNotFoundError(Exception):
    """The gateway answered ``not_found`` for the job's log; ``http_status`` is GitHub's answer."""

    def __init__(self, message: str, *, http_status: int = 404) -> None:
        super().__init__(message)
        self.http_status = http_status


@runtime_checkable
class ProtocolJobLogReader(Protocol):
    """Read one job's log through the gateway's job-log cache.

    ``cache_only=True`` probes the cache and raises :class:`JobLogCacheMissError` on a
    miss, making no GitHub call. ``offset_bytes`` and ``length_bytes`` read one window of the log
    instead of its tail (a record is built from the log's pages, OMN-23832). ``cache_only=False`` downloads the log into the cache
    when it is absent. Any other failure raises and is recorded against the run.
    """

    cache_path: str | None

    def read(
        self,
        repo: str,
        job_id: int,
        *,
        cache_only: bool,
        tail_bytes: int | None = None,
        offset_bytes: int | None = None,
        length_bytes: int | None = None,
    ) -> ModelJobLogTailResult: ...


@runtime_checkable
class ProtocolBatchProbe(Protocol):
    """A reader that probes the cache for many logs in one round trip.

    ``probe_many`` takes ``(repo, job_id, tail_bytes)`` triples and returns, per job id, the cached
    log or ``None`` for a miss. It makes no GitHub call.
    """

    def probe_many(
        self, runs: Sequence[tuple[str, int, int | None]]
    ) -> dict[int, ModelJobLogTailResult | None]: ...


__all__ = [
    "JobLogCacheMissError",
    "JobLogNotFoundError",
    "ProtocolBatchProbe",
    "ProtocolJobLogReader",
]
