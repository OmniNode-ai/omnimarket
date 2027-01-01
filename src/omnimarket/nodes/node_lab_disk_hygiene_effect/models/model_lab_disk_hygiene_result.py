# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Steps and totals of the lab disk hygiene handler (OMN-17427)."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneStep:
    """One Docker call: its step name, argv, exit code, the last line it printed and the space it gave back."""

    step: str
    argv: tuple[str, ...]
    exit_code: int
    detail: str = ""
    freed: str = ""


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneKeptVolume:
    """The state volume left by a removed builder, and the size of the build cache BuildKit reported in it."""

    volume: str
    size: str


@dataclass(frozen=True, slots=True)
class ModelLabDiskHygieneResult:
    """What the pass did. docker is absent, unreachable, dry-run or ran."""

    docker: str
    free_bytes_before: int
    free_bytes_after: int
    protected_projects: tuple[str, ...] = ()
    removed_containers: tuple[str, ...] = ()
    kept_containers: tuple[str, ...] = ()
    ghost_containers: tuple[str, ...] = ()
    removed_tmp: tuple[str, ...] = ()
    removed_tmp_bytes: int = 0
    # Dedicated builders whose record was gone: removed, or kept because something may still use them.
    removed_builders: tuple[str, ...] = ()
    kept_builders: tuple[str, ...] = ()
    # State volumes of the removed builders. The pass never removes one.
    kept_volumes: tuple[ModelLabDiskHygieneKeptVolume, ...] = ()
    steps: tuple[ModelLabDiskHygieneStep, ...] = ()
    errors: tuple[str, ...] = field(default_factory=tuple)
    # The one line the unit records, composed by the handler.
    line: str = ""

    @property
    def freed_bytes(self) -> int:
        return max(0, self.free_bytes_after - self.free_bytes_before)
