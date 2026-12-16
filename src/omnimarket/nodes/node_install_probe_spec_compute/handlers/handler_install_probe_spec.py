# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""HandlerInstallProbeSpec: the probe job spec of one install, refused by name when it lacks repo or ref (OMN-25600).

Pure definition-B compute: ``handle(request: ModelInstallProbeSpecInput) -> ModelInstallProbeSpec``. The placement wait is
the bound of the handler's config (default from the model, mirrored in contract.yaml), never a literal in the caller.
"""

from __future__ import annotations

import re

from omnimarket.models.install_probe_spec import (
    PROBE_REF_PATTERN,
    ModelInstallProbeSpec,
    ModelInstallProbeSpecConfig,
    ModelInstallProbeSpecInput,
)

_REF_RE = re.compile(PROBE_REF_PATTERN)


class HandlerInstallProbeSpec:
    """One probe job spec: accepted with repo and a 40-hex ref, refused by the name of each part it lacks."""

    def __init__(self, config: ModelInstallProbeSpecConfig | None = None) -> None:
        self.config = config if config is not None else ModelInstallProbeSpecConfig()

    def handle(self, request: ModelInstallProbeSpecInput) -> ModelInstallProbeSpec:
        """Check repo, then ref; the refusal names every part that is missing, in that order."""
        refused = tuple(
            name
            for name, ok in (
                ("repo", self._validate_repo(request)),
                ("ref", self._validate_ref(request)),
            )
            if not ok
        )
        return ModelInstallProbeSpec(
            accepted=not refused,
            refused_by=refused,
            reason=f"probe job spec lacks {', '.join(refused)}" if refused else "",
            repo=request.repo,
            ref=request.ref,
            lane=request.lane,
            ticket=request.ticket,
            placement_wait_s=self.config.placement_wait_s,
        )

    def _validate_repo(self, request: ModelInstallProbeSpecInput) -> bool:
        return bool(request.repo.strip())

    def _validate_ref(self, request: ModelInstallProbeSpecInput) -> bool:
        return _REF_RE.fullmatch(request.ref) is not None


__all__: list[str] = ["HandlerInstallProbeSpec"]
