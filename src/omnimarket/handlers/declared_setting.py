# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A runtime-declared setting read for node services, kept outside the node packages (OMN-27919)."""

from __future__ import annotations

import os
from collections.abc import Mapping


def declared_setting(name: str, environ: Mapping[str, str] | None = None) -> str:
    """The stripped value the runtime declares for ``name``; empty when it declares none."""
    source = os.environ if environ is None else environ
    return source.get(name, "").strip()


__all__: list[str] = ["declared_setting"]
