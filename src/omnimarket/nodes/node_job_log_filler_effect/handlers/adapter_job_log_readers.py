# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two readers of the filler's profiles (OMN-23032).

``InMemoryJobLogReader`` (profile ``inmemory``) fills this host's job-log cache through the
gateway's own ``JobLogCacheTransport``, with the token the gateway resolves at its boundary.
``BusJobLogReader`` (profile ``redpanda``) publishes the gateway's typed request on the
bus, so the deployed gateway fills its own, shared cache.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Sequence
from functools import partial
from pathlib import Path
from typing import cast

from omnimarket.handlers.scm.handler_gateway_read_client import (
    GATEWAY_BUS_LANE_ENV,
    GatewayRoute,
    read_in_process,
    read_over_bus,
)
from omnimarket.models.model_gateway_node_skew import (
    GatewayNotFoundError,
    GatewayReadError,
)
from omnimarket.models.model_github_gateway_io import (
    EnumGithubGatewayOperation,
    ModelGithubGatewayRequest,
    ModelJobLogTailResult,
    ModelNotCachedResult,
    ModelNotFoundResult,
)
from omnimarket.models.model_job_log_cache_miss import JOB_LOG_CACHE_MISS
from omnimarket.nodes.node_github_repo_gateway_effect.handlers.handler_github_repo_gateway import (
    JobLogCacheTransport,
)
from omnimarket.nodes.node_github_repo_gateway_effect.token_resolver import (
    resolve_github_token,
)
from omnimarket.nodes.node_github_repo_gateway_effect.transport import (
    GitHubReadTransportProtocol,
    RealGitHubReadTransport,
)
from omnimarket.nodes.node_job_log_filler_effect.protocols.protocol_job_log_reader import (
    JobLogCacheMissError,
    JobLogNotFoundError,
)


def _request(
    repo: str,
    job_id: int,
    *,
    cache_only: bool,
    tail_bytes: int,
    offset_bytes: int | None = None,
    length_bytes: int | None = None,
) -> ModelGithubGatewayRequest:
    return ModelGithubGatewayRequest(
        operation=EnumGithubGatewayOperation.JOB_LOG_TAIL,
        repo=repo,
        job_id=job_id,
        cache_only=cache_only,
        tail_bytes=tail_bytes,
        offset_bytes=offset_bytes,
        length_bytes=length_bytes,
    )


class InMemoryJobLogReader:
    """Fill this host's cache in process; the transport is built only for a live read."""

    def __init__(
        self,
        root: Path,
        *,
        ttl_seconds: int,
        tail_bytes: int,
        transport_factory: Callable[[], GitHubReadTransportProtocol] | None = None,
    ) -> None:
        self.cache_path: str | None = str(root)
        self._root = root
        self._ttl = ttl_seconds
        self._tail = tail_bytes
        self._factory = transport_factory or self._real_transport

    @staticmethod
    def _real_transport() -> GitHubReadTransportProtocol:
        return cast(
            GitHubReadTransportProtocol, RealGitHubReadTransport(resolve_github_token())
        )

    def probe_many(
        self, runs: Sequence[tuple[str, int, int | None]]
    ) -> dict[int, ModelJobLogTailResult | None]:
        """One local pass over the batch: the cache is a directory, so a batch is one call, not one per run."""
        return probe_many_in_memory(self, runs)

    def read(
        self,
        repo: str,
        job_id: int,
        *,
        cache_only: bool,
        tail_bytes: int | None = None,
        offset_bytes: int | None = None,
        length_bytes: int | None = None,
    ) -> ModelJobLogTailResult:
        transport = None if cache_only else self._factory()
        cache = JobLogCacheTransport(self._root, transport, ttl_seconds=self._ttl)
        result = cache.handle(
            _request(
                repo,
                job_id,
                cache_only=cache_only,
                tail_bytes=tail_bytes or self._tail,
                offset_bytes=offset_bytes,
                length_bytes=length_bytes,
            )
        )
        if isinstance(result, ModelNotCachedResult):
            raise JobLogCacheMissError(result.detail)
        if isinstance(result, ModelNotFoundResult):
            raise JobLogNotFoundError(result.detail, http_status=result.http_status)
        if not isinstance(result, ModelJobLogTailResult):
            raise GatewayReadError(f"gateway answered {type(result).__name__}")
        return result


def probe_many_in_memory(
    reader: InMemoryJobLogReader, runs: Sequence[tuple[str, int, int | None]]
) -> dict[int, ModelJobLogTailResult | None]:
    out: dict[int, ModelJobLogTailResult | None] = {}
    for repo, job_id, tail in runs:
        try:
            out[job_id] = reader.read(repo, job_id, cache_only=True, tail_bytes=tail)
        except JobLogCacheMissError:
            out[job_id] = None
    return out


class BusJobLogReader:
    """Ask the deployed gateway over the lane's bus; it fills its own cache."""

    def __init__(self, *, lane: str, timeout_seconds: float, tail_bytes: int) -> None:
        self.cache_path: str | None = None
        self._lane = lane
        self._timeout = timeout_seconds
        self._tail = tail_bytes

    def read(
        self,
        repo: str,
        job_id: int,
        *,
        cache_only: bool,
        tail_bytes: int | None = None,
        offset_bytes: int | None = None,
        length_bytes: int | None = None,
    ) -> ModelJobLogTailResult:
        # read_over_bus takes the lane from this variable, which the profile names.
        os.environ[GATEWAY_BUS_LANE_ENV] = self._lane
        try:
            result = read_over_bus(
                _request(
                    repo,
                    job_id,
                    cache_only=cache_only,
                    tail_bytes=tail_bytes or self._tail,
                    offset_bytes=offset_bytes,
                    length_bytes=length_bytes,
                ),
                timeout_s=self._timeout,
            )
        except GatewayNotFoundError as exc:
            raise JobLogNotFoundError(str(exc), http_status=exc.http_status) from exc
        except GatewayReadError as exc:
            # A gateway that predates the typed not_cached answer refuses the miss instead.
            if JOB_LOG_CACHE_MISS in str(exc):
                raise JobLogCacheMissError(str(exc)) from exc
            raise
        if isinstance(result, ModelNotCachedResult):
            raise JobLogCacheMissError(result.detail)
        if not isinstance(result, ModelJobLogTailResult):
            raise GatewayReadError(f"gateway answered {type(result).__name__}")
        return result


def build_gateway_reader(*, lane: str | None, timeout_seconds: float) -> GatewayRoute:
    """The gateway list reads: over the named bus lane, or in process when there is none."""
    if lane is None:
        return read_in_process
    return partial(read_over_bus, timeout_s=timeout_seconds, lane=lane)


__all__ = [
    "BusJobLogReader",
    "GatewayRoute",
    "InMemoryJobLogReader",
    "build_gateway_reader",
]
