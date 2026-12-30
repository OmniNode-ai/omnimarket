# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Validation of agent-provided text and resource names before persistence."""

from __future__ import annotations

import re
from functools import cache, cached_property
from importlib.resources import files

import yaml
from pydantic import BaseModel, ConfigDict


class ModelAgentPerformanceReviewSecretPatterns(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    key_names: frozenset[str]
    key_suffixes: tuple[str, ...]
    value_patterns: tuple[str, ...]

    @cached_property
    def value_pattern(self) -> re.Pattern[str]:
        return re.compile("|".join(self.value_patterns), re.IGNORECASE)


@cache
def _patterns() -> ModelAgentPerformanceReviewSecretPatterns:
    resource = files("omnimarket.models.agent_performance_review").joinpath(
        "secret_patterns.yaml"
    )
    return ModelAgentPerformanceReviewSecretPatterns.model_validate(
        yaml.safe_load(resource.read_text(encoding="utf-8"))
    )


_MASK = "[redacted]"
_URL_USERINFO = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")
_NAME_HEAD = re.compile(r"""([A-Za-z][A-Za-z0-9_.-]*)["']?\s*[=:]\s*""")
_VALUE = re.compile(r""""[^"]*"|'[^']*'|[^\s,;&]+""")


def _mask_named(text: str) -> str:
    """Replace the value that follows a credential-named key; the name and separator are kept."""
    rules = _patterns()
    kept: list[str] = []
    done = 0
    # The head alone is matched, so a plain word before a colon never swallows the named value after it.
    for head in _NAME_HEAD.finditer(text):
        name = re.sub(r"[^a-z0-9]", "", head[1].lower())
        if head.start() < done or not (
            name in rules.key_names
            or name.endswith((*rules.key_suffixes, "password", "passwd", "pwd"))
        ):
            continue
        value = _VALUE.match(text, head.end())
        if value is None:
            continue
        kept.append(f"{text[done : head.end()]}{_MASK}")
        done = value.end()
    return "".join((*kept, text[done:]))


def mask_credentials(text: str) -> str:
    """The text with every credential-shaped value, URL userinfo and credential-named value replaced (OMN-28112)."""
    text = _patterns().value_pattern.sub(_MASK, text)
    text = _URL_USERINFO.sub(rf"\g<1>{_MASK}@", text)
    return _mask_named(text)


def credential_free_text(text: str) -> str:
    if _patterns().value_pattern.search(text):
        raise ValueError("credential-shaped value is not allowed")
    return text


def credential_free_resource_name(name: str) -> str:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    rules = _patterns()
    if normalized in rules.key_names or normalized.endswith(rules.key_suffixes):
        raise ValueError("credential-shaped resource name is not allowed")
    return credential_free_text(name)
