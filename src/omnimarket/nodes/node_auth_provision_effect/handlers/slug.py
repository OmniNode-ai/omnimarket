# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tenant slug candidates from a canonical email prefix (port of the onex-api derivation)."""

from __future__ import annotations

import hashlib
import re

SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,61}[a-z0-9]$")
RESERVED = frozenset({"admin", "api", "www", "root", "support", "system", "onex"})


def slug_candidates(sub: str, email: str) -> tuple[str, ...]:
    """Prefix, prefix with a subject-hash suffix, then a pure subject-hash slug."""
    digest = hashlib.sha256(sub.encode()).hexdigest()
    prefix = re.sub(r"[^a-z0-9-]+", "-", email.split("@", 1)[0].lower()).strip("-")
    prefix = prefix[:50].strip("-")
    out: list[str] = []
    if SLUG_PATTERN.match(prefix) and prefix not in RESERVED:
        out.append(prefix)
    if SLUG_PATTERN.match(prefix):
        out.append(f"{prefix}-{digest[:6]}")
    out.append(f"t-{digest[:12]}")
    return tuple(out)
