# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21313: the attempt record accepts ``endpoint_source`` before it is emitted.

A receipt is to name which declared source supplied a rung's endpoint. The
pinned consumer refuses a key it does not know, so the key is accepted and
dropped here first, and declared by a later change (the wire-compatibility gate).
"""

from __future__ import annotations

import pytest

from omnimarket.models.delegation.wire import model_delegate_skill_response
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)

pytestmark = pytest.mark.unit

_ATTEMPT = {
    "tier": "local",
    "backend_id": "local-heavy-reasoning",
    "model_id": "a-local-model",
    "quality_gate_passed": True,
}


@pytest.mark.parametrize("value", ["local_endpoints", None])
def test_an_attempt_carrying_endpoint_source_decodes(value: str | None) -> None:
    record = ModelDelegateSkillAttemptRecord.model_validate(
        _ATTEMPT | {"endpoint_source": value}
    )
    assert record.backend_id == "local-heavy-reasoning"
    assert "endpoint_source" not in record.model_dump(mode="json")


def test_endpoint_source_is_a_forthcoming_attempt_key_only() -> None:
    assert "endpoint_source" in model_delegate_skill_response._FORTHCOMING_ATTEMPT_KEYS
    assert "endpoint_source" not in ModelDelegateSkillAttemptRecord.model_fields
