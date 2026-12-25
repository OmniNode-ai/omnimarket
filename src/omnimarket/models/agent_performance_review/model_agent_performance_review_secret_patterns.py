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
