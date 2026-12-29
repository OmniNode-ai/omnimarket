# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ports of the pool's reading pass: the pool's rows, the call that reads a label, the publisher."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Protocol

from pydantic import BaseModel, SecretStr

from omnimarket.models.delegation.model_claude_credential_probe import (
    ModelClaudeUsageReport,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_pool import (
    ModelClaudeTokenPoolRequest,
    ModelClaudeTokenPoolResult,
)

#: (argv, stdin text, environment) -> (return code, stdout): the limit probe's runner.
PoolUsageProbeRunner = Callable[[Sequence[str], str, dict[str, str]], tuple[int, str]]


class ProtocolPoolUsageProbe(Protocol):
    """A probe of one label; only its call matters here."""

    def probe(self, label: str) -> object: ...


#: Builds the probe over a token source and a runner.
PoolUsageProbeFactory = Callable[
    [Callable[[str], SecretStr | None], PoolUsageProbeRunner], ProtocolPoolUsageProbe
]


class ProtocolPoolUsageRows(Protocol):
    """The pool: its status carries one reading per label, record_usage stores one report."""

    def handle(
        self, request: ModelClaudeTokenPoolRequest
    ) -> ModelClaudeTokenPoolResult: ...


class ProtocolPoolUsageReader(Protocol):
    """What one call under each label's token reports about its usage windows."""

    def read_usage(
        self, labels: Sequence[str]
    ) -> dict[str, tuple[ModelClaudeUsageReport, ...]]: ...


class ProtocolPoolUsagePublisher(Protocol):
    """Sends one command on a topic."""

    def publish(self, topic: str, event: BaseModel) -> None: ...


__all__ = [
    "PoolUsageProbeFactory",
    "PoolUsageProbeRunner",
    "ProtocolPoolUsageProbe",
    "ProtocolPoolUsagePublisher",
    "ProtocolPoolUsageReader",
    "ProtocolPoolUsageRows",
]
