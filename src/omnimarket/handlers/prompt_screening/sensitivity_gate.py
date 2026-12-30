# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Data sensitivity gate for delegation admission (OMN-21097).

Port of ``src/omniclaude/delegation/sensitivity_gate.py`` at omniclaude
3b7fc794d: omnimarket cannot import omniclaude, and admission and the prompt
hook must refuse everything that gate refuses. This copy refuses more: a secret
given in ordinary words (``stated_secret``, OMN-26620).

Checks tool inputs for secrets, credentials, and PII before any cloud routing.
Default policy: sensitive inputs route local-only, never to cloud.
Cloud routing requires explicit opt-in per task class in the contract.
"""

from __future__ import annotations

import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from omnimarket.handlers.prompt_screening.key_shapes import KEY_SHAPES
from omnimarket.handlers.prompt_screening.named_secrets import gives_a_named_secret
from omnimarket.handlers.prompt_screening.stated_secret import states_a_secret


class EnumSensitivityPolicy(StrEnum):
    """Routing policy produced by the sensitivity gate."""

    LOCAL_ONLY = "local_only"
    CLOUD_ALLOWED = "cloud_allowed"
    BLOCKED = "blocked"


class ModelSensitivityResult(BaseModel):
    """Result of a sensitivity gate check."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    is_sensitive: bool
    reasons: list[str]
    policy: EnumSensitivityPolicy


# ---------------------------------------------------------------------------
# Compiled patterns — module-level to avoid re-compilation on every call
# ---------------------------------------------------------------------------

# API keys / tokens. Every pattern is ASCII-only (re.A, OMN-23413): a key written
# directly next to CJK or other non-ASCII text still meets a word boundary.
_RE_BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*", re.I | re.A)
# Provider-prefixed keys (Anthropic, OpenAI project or service, OpenRouter) take
# hyphens; any other sk- key is 20+ alphanumerics, so sk-add-user-profile is a name.
_RE_SK_PREFIX = re.compile(
    r"(?ai)\bsk-(?:(?:ant|proj|svcacct|admin|or)-[\w-]{20,}|[A-Za-z0-9]{20,})"
)
_RE_PK_PREFIX = re.compile(r"\bpk_[A-Za-z0-9]{20,}", re.I | re.A)
_RE_AKIA = re.compile(r"\b(?:AKIA[A-Z0-9]{16}\b|AIza[0-9A-Za-z_\-]{35})", re.A)
# GitHub: classic 36+, fine-grained, and stateless App installation tokens
# ghs_<app id>_<JWT> (about 520 characters with underscores and dots). That one is
# read once for each run of its signs, to keep the time in step with the text.
_RE_GH_TOKEN = re.compile(
    r"(?a)\b(?:gh[pousr]_[^\W_]{36,}|github_pat_\w{22,})"
    r"|(?<![\w-])(?>[\w-]*?\bghs_\d+_)[\w-]++\.[\w.-]{20,}"
)
_RE_SLACK_TOKEN = re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}", re.I | re.A)
_RE_GENERIC_TOKEN = re.compile(
    r"\b(?:api[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*['\"]?[A-Za-z0-9\-._~+/]{16,}",
    re.I | re.A,
)

# Private keys. One repetition only, to keep the time in step with the text.
_RE_PRIVATE_KEY = re.compile(
    r"-----BEGIN(?=\s)[A-Z\s]*(?<=\s)PRIVATE KEY-----", re.IGNORECASE
)

# Credentials in key=value patterns
_RE_PASSWORD_KV = re.compile(
    r"\b(?:password|passwd|secret|token)\s*[=:]\s*[^\s,;\"']{4,}", re.I | re.A
)

# Environment variable dumps containing sensitive keys
_RE_ENV_SENSITIVE = re.compile(
    r"\b(?:AWS_SECRET_ACCESS_KEY|AWS_SECRET_KEY|AWS_SESSION_TOKEN|"
    r"DATABASE_URL|DB_PASSWORD|"
    r"POSTGRES_PASSWORD|MYSQL_PASSWORD|REDIS_PASSWORD|"
    r"SECRET_KEY|PRIVATE_KEY|API_KEY|AUTH_TOKEN)\s*[=:]",
    re.I | re.A,
)

# PII patterns
_RE_EMAIL = re.compile(
    r"\b[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,255}\.[A-Za-z]{2,}\b", re.A
)
_RE_PHONE_US = re.compile(r"(?a)\b(?:\+1[-\s.]?)?\(?\d{3}\)?[-\s.]?\d{3}[-\s.]?\d{4}\b")
_RE_SSN = re.compile(r"\b\d{3}-\d{2}-\d{4}\b", re.A)

# ---------------------------------------------------------------------------
# Gate
# ---------------------------------------------------------------------------

#: A key, a password or a token. The lines of a file are asked these too (OMN-28191).
SECRET_CHECKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (_RE_BEARER, "Bearer token detected"),
    (_RE_SK_PREFIX, "Secret key (sk-) detected"),
    (_RE_PK_PREFIX, "Public/private key (pk_) detected"),
    (_RE_AKIA, "AWS access key (AKIA) or Google API key detected"),
    (_RE_GH_TOKEN, "GitHub personal access token or app token detected"),
    (_RE_SLACK_TOKEN, "Slack API token detected"),
    (_RE_GENERIC_TOKEN, "Generic API key or token in key=value form"),
    (KEY_SHAPES, "A provider's key or a signed login token detected"),
    (_RE_PRIVATE_KEY, "PEM private key block detected"),
    (_RE_PASSWORD_KV, "Password or secret in key=value form"),
    (_RE_ENV_SENSITIVE, "Sensitive environment variable assignment"),
)
_CHECKS: tuple[tuple[re.Pattern[str], str], ...] = (
    *SECRET_CHECKS,
    (_RE_EMAIL, "Email address (PII) detected"),
    (_RE_PHONE_US, "Phone number (PII) detected"),
    (_RE_SSN, "Social Security Number (PII) detected"),
)


class SensitivityGate:
    """Check tool inputs for sensitive data before delegation routing."""

    def check(self, tool_input: str) -> ModelSensitivityResult:
        """Scan tool_input for secrets, credentials, and PII.

        Returns a ModelSensitivityResult. If any pattern matches, is_sensitive
        is True and policy is LOCAL_ONLY. Otherwise policy is CLOUD_ALLOWED.
        """
        reasons = [label for pattern, label in _CHECKS if pattern.search(tool_input)]
        if states_a_secret(tool_input):
            reasons.append("Password or secret given in words")
        if gives_a_named_secret(tool_input):
            reasons.append("A key or password given to a name")

        if reasons:
            return ModelSensitivityResult(
                is_sensitive=True,
                reasons=reasons,
                policy=EnumSensitivityPolicy.LOCAL_ONLY,
            )

        return ModelSensitivityResult(
            is_sensitive=False,
            reasons=[],
            policy=EnumSensitivityPolicy.CLOUD_ALLOWED,
        )
