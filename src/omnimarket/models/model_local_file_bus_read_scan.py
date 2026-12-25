# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and verdict of the local-file-where-a-bus-read-exists scan (OMN-26316)."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelLocalFileBusReadScanRequest(BaseModel):
    """The entries found now, the committed baseline, and the merge base's baseline when known.

    An entry is ``<category> <repo-relative path>``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    found: tuple[str, ...]
    baseline: tuple[str, ...]
    base_baseline: tuple[str, ...] | None = None


class ModelLocalFileBusReadScanVerdict(BaseModel):
    """``added``: found but not listed; ``stale``: listed but no longer found; ``raised``: listed beyond the base's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    ok: bool
    count: int
    added: tuple[str, ...] = ()
    stale: tuple[str, ...] = ()
    raised: tuple[str, ...] = ()
