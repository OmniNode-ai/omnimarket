# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Load the shipped extraction rules and their hash (the handler itself reads no file)."""

from __future__ import annotations

from pathlib import Path

from omnimarket.nodes.node_record_summary_fact_check_compute.models.model_record_summary_fact_check import (
    ModelExtractionRules,
    rules_hash,
)

RULES_PATH = Path(__file__).parent / "rules" / "record_summary_rules.v1.json"


def load_current_rules() -> ModelExtractionRules:
    text = RULES_PATH.read_text("utf-8")  # node-purity-ok: shipped rules data
    return ModelExtractionRules.model_validate_json(text)


def current_rules_hash() -> str:
    return rules_hash(load_current_rules())
