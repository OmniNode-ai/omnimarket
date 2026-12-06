# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tenant slug derivation of self-service signup, ported unchanged from the onex-api provision route."""

from __future__ import annotations

import hashlib
import re

SLUG_MAX_LENGTH = 63
_SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9-]{1,61}[a-z0-9]$")
RESERVED_SLUGS = frozenset(
    {
        "admin", "administrator", "api", "app", "auth", "billing", "console",
        "dashboard", "demo", "dev", "docs", "health", "help", "internal", "login",
        "manage", "omninode", "platform", "provision", "public", "register", "root",
        "staging", "static", "status", "support", "system", "test", "www",
    }
)  # fmt: skip


def derive_slug_from_email(email: str) -> str:
    """Local part, lowercased, non-alphanumerics to hyphens, a letter first, at most 57 characters."""
    local_part = email.split("@", maxsplit=1)[0] if "@" in email else email
    slug = re.sub(r"[^a-z0-9]+", "-", local_part.lower()).strip("-")
    if slug and not slug[0].isalpha():
        slug = "t-" + slug
    slug = slug[:57].strip("-")
    return slug if len(slug) >= 2 else "tenant"


def slug_with_suffix(base: str, sub: str) -> str:
    """The base with a 6-character sha256(sub) suffix, for a collision."""
    suffix = hashlib.sha256(sub.encode()).hexdigest()[:6]
    return f"{base[: SLUG_MAX_LENGTH - 7].rstrip('-')}-{suffix}"


def is_valid_slug(slug: str) -> bool:
    return bool(_SLUG_PATTERN.match(slug)) and slug not in RESERVED_SLUGS


def resolve_slug(email: str, sub: str) -> str:
    base = derive_slug_from_email(email)
    return base if is_valid_slug(base) else slug_with_suffix(base, sub)


def last_resort_slug(sub: str) -> str:
    return "t-" + hashlib.sha256(sub.encode()).hexdigest()[:12]


__all__: list[str] = [
    "RESERVED_SLUGS",
    "derive_slug_from_email",
    "is_valid_slug",
    "last_resort_slug",
    "resolve_slug",
    "slug_with_suffix",
]
