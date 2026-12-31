# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The secret patterns of the public hook plugin's ``secret_redactor`` (OMN-27481).

A verbatim copy of ``SECRET_PATTERNS`` in ``plugins/onex/hooks/lib/secret_redactor.py``
of OmniNode-ai/omniclaude: omniclaude depends on this package, so this package cannot
import it. Change the patterns there first, then copy them here.
"""

from __future__ import annotations

import re
from typing import Final

SECRET_PATTERNS: Final[tuple[tuple[re.Pattern[str], str], ...]] = (
    (re.compile(r"\bsk-[a-zA-Z0-9]{20,}", re.IGNORECASE), "sk-***REDACTED***"),
    (re.compile(r"\bAKIA[A-Z0-9]{16}", re.IGNORECASE), "AKIA***REDACTED***"),
    (re.compile(r"\bghp_[a-zA-Z0-9]{36}", re.IGNORECASE), "ghp_***REDACTED***"),
    (re.compile(r"\bgho_[a-zA-Z0-9]{36}", re.IGNORECASE), "gho_***REDACTED***"),
    (
        re.compile(r"\bxox[baprs]-[a-zA-Z0-9-]{10,}", re.IGNORECASE),
        "xox*-***REDACTED***",
    ),
    (
        re.compile(r"\b(?:sk|pk|rk)_(?:live|test)_[a-zA-Z0-9]{24,}", re.IGNORECASE),
        "stripe_***REDACTED***",
    ),
    (re.compile(r"\bAIza[0-9A-Za-z\-_]{35}"), "AIza***REDACTED***"),
    (
        re.compile(r"\beyJ[a-zA-Z0-9_-]*\.eyJ[a-zA-Z0-9_-]*\.[a-zA-Z0-9_-]*"),
        "jwt_***REDACTED***",
    ),
    (
        re.compile(
            r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----"
        ),
        "-----BEGIN ***REDACTED*** PRIVATE KEY-----",
    ),
    (
        re.compile(
            r"(Bearer\s+)(?!(?i:\*\*\*REDACTED\*\*\*|[\[(<]redacted))"
            r"[a-zA-Z0-9._-]{20,}",
            re.IGNORECASE,
        ),
        r"\1***REDACTED***",
    ),
    (
        re.compile(
            r"(://[^:/\s@]+:)(?!(?i:\*\*\*REDACTED\*\*\*|[\[(<]redacted))"
            r"[^@/\s]+(@)"
        ),
        r"\1***REDACTED***\2",
    ),
    (
        re.compile(
            r"(\b(?:password|passwd|secret|token|api_key|apikey|auth)\s*"
            r"(?:=[ \t]*|:(?!\s)|:[ \t]+"
            r"(?=['\"]?[^\s'\"]*(?:[0-9!@#$%^&*()+]|(?-i:[a-z][A-Z])))))"
            r"['\"]?"
            r"(?!(?i:\*\*\*REDACTED\*\*\*|[\[(<]redacted))"
            r"(?!(?-i:[a-z_]+(?:\.[a-z_]+)+)(?![A-Za-z0-9_.\-]))"
            r"[^\s'\"]{8,}['\"]?",
            re.IGNORECASE,
        ),
        r"\1***REDACTED***",
    ),
    (
        re.compile(
            r'(["\']?[A-Za-z][A-Za-z0-9_]*(?:secret|token|passwd|password|'
            r'apikey|api_key|credential)[A-Za-z0-9_]*(?<!tokens)["\']?\s*[:=][ \t]*)'
            r"""["']?"""
            r"(?!(?i:\*\*\*REDACTED\*\*\*|[\[(<]redacted))"
            r"(?!(?-i:[a-z_]+(?:\.[a-z_]+)+)(?![A-Za-z0-9_.\-]))"
            r"[A-Za-z0-9+/=_.\-]{8,}",
            re.IGNORECASE,
        ),
        r"\1***REDACTED***",
    ),
    (
        re.compile(
            r"((?i:\b(?:password|passwd|secret|credential|api[_ ]?key|token)\b"
            r"(?:\s+\S+){0,4}?\s+(?:is|was|[=:])\s*)[`'\"]?)"
            r"(?!(?i:\*\*\*REDACTED\*\*\*|[\[(<]redacted))"
            r"(?=[A-Za-z0-9!@#$%^&*()_+\-.]*(?:[0-9!@#$%^&*()+]|[a-z][A-Z]))"
            r"([A-Za-z0-9!@#$%^&*()_+\-.]{10,})"
        ),
        r"\1***REDACTED***",
    ),
)

__all__ = ["SECRET_PATTERNS"]
