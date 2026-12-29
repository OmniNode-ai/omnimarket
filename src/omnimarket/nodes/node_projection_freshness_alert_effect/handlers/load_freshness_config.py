# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Fail closed on absent or malformed policy, source or checks."""

from pathlib import Path
from typing import Any

import yaml
from pydantic import TypeAdapter, ValidationError

from omnimarket.nodes.node_projection_freshness_alert_effect.models import (
    FreshnessPolicyError,
    ModelCoverageCheck,
    ModelFreshnessCheck,
    ModelFreshnessPolicy,
    ModelReadsSource,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.models.model_table_silence import (
    ModelTableSilenceCheckConfig,
)


def load_freshness_config(
    contract_path: Path,
) -> tuple[ModelFreshnessPolicy, ModelReadsSource, tuple[ModelFreshnessCheck, ...]]:
    """Read all required blocks once; a configuration error has no fallback."""
    try:
        raw: Any = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise FreshnessPolicyError("freshness contract must be a mapping")
        policy = ModelFreshnessPolicy.model_validate(raw["freshness_policy"])
        source = ModelReadsSource.model_validate(raw["reads_source"])
        checks = TypeAdapter(tuple[ModelFreshnessCheck, ...]).validate_python(
            raw["freshness_checks"]
        )
        if not checks or len({check.check_id for check in checks}) != len(checks):
            raise FreshnessPolicyError(
                "freshness_checks must be nonempty with unique check_id values"
            )
        return policy, source, checks
    except (OSError, yaml.YAMLError, KeyError, ValidationError) as exc:
        raise FreshnessPolicyError(
            f"invalid freshness contract at {contract_path}: {exc}"
        ) from exc


def load_coverage_checks(contract_path: Path) -> tuple[ModelCoverageCheck, ...]:
    """Read the optional coverage_checks block; a malformed block fails closed."""
    try:
        raw: Any = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise FreshnessPolicyError("freshness contract must be a mapping")
        if "coverage_checks" not in raw:
            return ()
        checks = TypeAdapter(tuple[ModelCoverageCheck, ...]).validate_python(
            raw["coverage_checks"]
        )
        if len({check.check_id for check in checks}) != len(checks):
            raise FreshnessPolicyError(
                "coverage_checks must have unique check_id values"
            )
        return checks
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise FreshnessPolicyError(
            f"invalid coverage checks at {contract_path}: {exc}"
        ) from exc


def load_table_silence_config(
    contract_path: Path,
) -> ModelTableSilenceCheckConfig | None:
    """Read the optional declared_table_check block; a malformed block fails closed."""
    try:
        raw: Any = yaml.safe_load(contract_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise FreshnessPolicyError("freshness contract must be a mapping")
        if "declared_table_check" not in raw:
            return None
        return ModelTableSilenceCheckConfig.model_validate(raw["declared_table_check"])
    except (OSError, yaml.YAMLError, ValidationError) as exc:
        raise FreshnessPolicyError(
            f"invalid declared table check at {contract_path}: {exc}"
        ) from exc
