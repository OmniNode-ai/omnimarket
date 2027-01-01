# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Prove the optional naive_reset_timezone key is accepted consumer-first.

A rule may come with the IANA zone for reset timestamps without an offset.
This reader checks the zone and drops it without declaring the field, so no
rule can carry the key to a reader installed before this one.
"""

from __future__ import annotations

import json
from pathlib import Path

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


@pytest.mark.parametrize("zone", ["Asia/Shanghai", "UTC", None])
def test_naive_reset_timezone_is_accepted_and_never_emitted(zone: str | None) -> None:
    rule = _rule(naive_reset_timezone=zone)
    assert rule == _rule()
    assert "naive_reset_timezone" not in rule.model_dump(mode="json")
    assert "naive_reset_timezone" not in rule.model_dump_json()


def test_the_zone_is_not_declared_so_an_older_reader_never_meets_it() -> None:
    assert "naive_reset_timezone" not in ModelQuotaCodeRule.model_fields


def test_a_key_nobody_announced_is_still_refused() -> None:
    with pytest.raises(ValidationError):
        _rule(naive_reset_zone="Asia/Shanghai")
    with pytest.raises(ValidationError):
        _rule(naive_reset_timezone="UTC", naive_reset_zone="Asia/Shanghai")


@pytest.mark.parametrize("zone", ["Not/AZone", "", 8])
def test_unknown_naive_reset_timezone_is_refused(zone: object) -> None:
    with pytest.raises(ValidationError):
        _rule(naive_reset_timezone=zone)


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
