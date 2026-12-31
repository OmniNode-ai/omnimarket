# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prove the optional naive_reset_timezone key is accepted consumer-first.

A rule may declare the IANA zone for reset timestamps without an offset,
but no packaged rule declares it yet, so dumps of packaged rules must not
carry the key and must still validate against the legacy consumer schema.
"""

from __future__ import annotations

import json
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from omnimarket.inference.provider_quota_policy import load_provider_quota_policy
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    EnumQuotaDisposition,
    ModelQuotaCodeRule,
)

pytestmark = pytest.mark.unit

FIXTURE = (
    Path(__file__).parents[2] / "fixtures/delegation/quota_rule_legacy_schema.json"
)


def _rule(**kwargs: object) -> ModelQuotaCodeRule:
    return ModelQuotaCodeRule(
        code="429",
        disposition=EnumQuotaDisposition.RETRYABLE,
        **kwargs,
    )


def test_naive_reset_timezone_validates_and_holds_zone() -> None:
    rule = _rule(naive_reset_timezone="Asia/Shanghai")
    assert rule.naive_reset_timezone == ZoneInfo("Asia/Shanghai")


def test_missing_naive_reset_timezone_defaults_to_none_and_is_excluded() -> None:
    rule = _rule()
    assert rule.naive_reset_timezone is None
    assert "naive_reset_timezone" not in rule.model_dump(mode="json")
    assert "naive_reset_timezone" not in rule.model_dump_json()


def test_unknown_naive_reset_timezone_is_refused() -> None:
    with pytest.raises(ValidationError):
        _rule(naive_reset_timezone="Not/AZone")


def test_packaged_rules_dump_without_key_and_match_legacy_schema() -> None:
    fixture = json.loads(FIXTURE.read_text())
    validator = Draft202012Validator(fixture["schema"])
    policy = load_provider_quota_policy()
    seen = 0
    for provider in policy.providers:
        for rule in provider.codes:
            seen += 1
            dumped = rule.model_dump(mode="json")
            assert "naive_reset_timezone" not in dumped
            validator.validate(dumped)
    assert seen >= 1
