# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Extraction rules for the record-summary fact check, kept as data beside the node, with their hash."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

RULES_FILE = Path(__file__).resolve().parent.parent / "extraction_rules.v1.yaml"


class ModelFieldRule(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    critical: bool
    pattern: str
    attribute: str = ""
    entity: str = ""
    fixed_value: str = ""
    attribute_map: dict[str, str] = Field(default_factory=dict)


class ModelExtractionRules(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    rules_version: str
    author_id: str
    author_model_family: str
    mandatory_checks: tuple[str, ...]
    allow_derived_sums: bool
    status_words: tuple[str, ...]
    slot_words: tuple[str, ...]
    absence_terms: tuple[str, ...]
    negators: tuple[str, ...]
    fields: tuple[ModelFieldRule, ...]

    @property
    def critical_fields(self) -> frozenset[str]:
        return frozenset(f.name for f in self.fields if f.critical)


def rules_hash(rules: ModelExtractionRules) -> str:
    """sha256 of the rules' canonical JSON form (sorted keys, no whitespace)."""
    canonical = json.dumps(
        rules.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def load_default_rules() -> ModelExtractionRules:
    return ModelExtractionRules.model_validate(yaml.safe_load(RULES_FILE.read_text()))


__all__ = [
    "RULES_FILE",
    "ModelExtractionRules",
    "ModelFieldRule",
    "load_default_rules",
    "rules_hash",
]
