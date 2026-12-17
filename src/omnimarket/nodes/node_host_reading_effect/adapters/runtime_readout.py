# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fetch the dev runtime's /ready body and parse counts over HTTP, on the host the probe runs on."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from omnimarket.models.boot_hotload.model_boot_hotload import (
    ModelBootHotloadRequest,
    ModelBootHotloadResult,
    ModelParseCounts,
)
from omnimarket.nodes.node_host_reading_effect.overlay import ModelRuntimeReadySettings
from omnimarket.nodes.node_host_reading_effect.protocols import (
    ProtocolBootHotloadProve,
)


def _fetch(url: str, timeout: int) -> dict[str, Any]:
    """The JSON object at ``url``. A 503 /ready still carries its body, so an HTTP error body is read."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
    body = json.loads(raw)
    if not isinstance(body, dict):
        raise ValueError("body-not-an-object")
    return body


class UnwiredRuntimeReadout:
    """The readout of a run that wired none: it cannot read, so every item reads UNKNOWN."""

    def read(self, settings: ModelRuntimeReadySettings) -> ModelBootHotloadResult:
        raise OSError("runtime readout is not wired")


class HttpRuntimeReadout:
    def __init__(
        self,
        environ: Mapping[str, str],
        prover: ProtocolBootHotloadProve,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._environ = environ
        self._prover = prover
        self._clock = clock

    def read(self, settings: ModelRuntimeReadySettings) -> ModelBootHotloadResult:
        base = self._environ.get(settings.base_url_env, "").strip().rstrip("/")
        if not base:
            raise OSError(f"{settings.base_url_env} is not set")
        ready = _fetch(base + settings.ready_path, settings.timeout_seconds)
        counts: ModelParseCounts | None = None
        if settings.parse_counts_path is not None:
            try:
                counts = ModelParseCounts.model_validate(
                    _fetch(base + settings.parse_counts_path, settings.timeout_seconds)
                )
            except (OSError, ValueError, ValidationError):
                # Counts the runtime does not serve read unread, never zero.
                counts = None
        request = ModelBootHotloadRequest(
            target=settings.target,
            read_at=self._clock().strftime("%Y-%m-%dT%H:%M:%SZ"),
            ready=ready,
            parse_counts=counts,
        )
        return self._prover.handle(request)
