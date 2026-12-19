# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a rung's served model name is the ruled local model (OMN-26905)."""

from __future__ import annotations


def serves_ruled_model(served: str, ruled: str, variant_separator: str) -> bool:
    """True when ``served`` is ``ruled`` or ``ruled`` + separator + a non-empty variant suffix."""
    prefix = ruled + variant_separator
    return served == ruled or (served.startswith(prefix) and len(served) > len(prefix))
