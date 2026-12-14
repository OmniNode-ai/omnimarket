# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The pricing block of the ONEX home's config.yaml, as a baseline overlay.

OMN-24615 AC2: a local run has no overlay in hand, so without this the
configured ``pricing.baseline_model`` was never read and every local saving was
priced against the code default. Only the ``pricing`` block is returned. A
missing, unreadable or malformed file is no configuration: the resolver then
falls through to its next source, exactly as with an empty overlay.
"""

from __future__ import annotations

import functools
from pathlib import Path

import yaml

__all__ = ["local_pricing_overlay"]


@functools.lru_cache(maxsize=8)
def _parsed_config(path: Path, mtime_ns: int, size: int) -> object:
    """The parsed config.yaml at one (mtime, size); a changed file is a new key and is read again."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def local_pricing_overlay(onex_home: Path | None = None) -> dict[str, object]:
    """``{"pricing": {...}}`` from ``<onex_home>/config.yaml``, else ``{}``.

    OMN-26739: the file is parsed once per (mtime, size), not once per call; a pass
    that figures every stored run asks for the overlay once per run.
    """
    path = (onex_home or Path.home() / ".onex") / "config.yaml"
    try:
        stat = path.stat()
        raw = _parsed_config(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, UnicodeError, yaml.YAMLError):
        return {}
    pricing = raw.get("pricing") if isinstance(raw, dict) else None
    return {"pricing": dict(pricing)} if isinstance(pricing, dict) else {}
