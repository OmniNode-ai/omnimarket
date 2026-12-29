# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read one name from a host env file that only its owner can read (OMN-25590).

A file whose mode grants anything to group or others is not read. Nothing is printed or logged.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from pathlib import Path

from pydantic import SecretStr

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_host_env_value import (
    ModelHostEnvValueRequest,
    ModelHostEnvValueResult,
)


class HandlerHostEnvValue:
    """The value of one name in an owner-only env file, or empty."""

    def handle(self, request: ModelHostEnvValueRequest) -> ModelHostEnvValueResult:
        path = Path(request.path)
        if not path.is_file() or path.stat().st_mode & 0o077:
            return ModelHostEnvValueResult()
        for raw in path.read_text(encoding="utf-8").splitlines():
            name, separator, value = raw.strip().removeprefix("export ").partition("=")
            if separator and name.strip() == request.name:
                return ModelHostEnvValueResult(
                    value=SecretStr(value.strip().strip("\"'"))
                )
        return ModelHostEnvValueResult()

    def reader(self, queue: Mapping[str, object]) -> Callable[[str], str]:
        """``handle`` over the env file the lane queue's contract block names, for a caller that asks by name."""
        path = str(queue["identity_env_file"])

        def value_of(name: str) -> str:
            request = ModelHostEnvValueRequest(path=path, name=name)
            return self.handle(request).value.get_secret_value()

        return value_of
