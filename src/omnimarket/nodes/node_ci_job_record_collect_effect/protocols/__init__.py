# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The two reads the collection needs."""

from __future__ import annotations

from typing import Protocol

from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelDeclaredLimit,
)


class ProtocolWorkerLogSource(Protocol):
    def containers(self, *, timeout_s: float) -> list[str]:
        """Every running container; OSError when none can be listed."""
        ...

    def files(self, container: str, *, timeout_s: float) -> list[str]:
        """Every worker log the container holds now."""
        ...

    def read(self, name: str, *, timeout_s: float) -> str: ...


class ProtocolDeclaredLimits(Protocol):
    def declared(
        self, *, repository: str, path: str, sha: str, job: str, timeout_s: float
    ) -> ModelDeclaredLimit: ...


__all__ = ["ProtocolDeclaredLimits", "ProtocolWorkerLogSource"]
