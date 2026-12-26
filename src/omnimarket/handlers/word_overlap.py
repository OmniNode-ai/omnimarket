# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The word overlap of two texts: the lexical score of the reuse matcher and the reuse search."""

from __future__ import annotations

import re

_WORD_RE = re.compile(r"[a-z0-9]+")


def _tokenize(text: str) -> frozenset[str]:
    """Lowercase word-token set for deterministic lexical comparison."""
    return frozenset(_WORD_RE.findall(text.lower()))


def similarity(left: str, right: str) -> float:
    """Token-set Jaccard similarity in [0.0, 1.0]. Deterministic, symmetric."""
    first, second = _tokenize(left), _tokenize(right)
    union = first | second
    if not union:
        return 0.0
    return len(first & second) / len(union)


__all__ = ["similarity"]
