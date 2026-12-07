# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, item 5 (AC117): a call the provider said not to retry.

Failure mode: ``x-should-retry: false`` (Anthropic
https://platform.claude.com/docs/en/api/errors#retries, Reflection
https://developers.reflection.ai/errors.md) is dropped on the way to the
orchestrator and the same customer backend is asked again.
"""

from __future__ import annotations

from typing import Any

import pytest
from omnibase_core.models.delegation.wire import ModelInferenceIntent

from omnimarket.nodes.node_delegation_orchestrator.models.model_routing_intent import (
    ModelRoutingIntent,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]


def test_the_orchestrator_does_not_reissue_a_call_the_provider_said_not_to_retry(
    frontier_unconfigured_bifrost: None,
) -> None:
    from omnimarket.inference.provider_response_error import NO_RETRY_MARKER
    from tests.unit.delegation.test_omn25506_wrong_customer_key_is_a_typed_refusal import (
        _run_to_the_end,
    )

    unavailable = "provider HTTP 503 Unavailable for https://api.anthropic.com/v1/chat/completions"
    seen_plain, _ = _run_to_the_end(unavailable)
    seen_marked, _ = _run_to_the_end(f"{unavailable} | {NO_RETRY_MARKER}")

    def reissues(seen: list[Any]) -> int:
        return len(
            [
                e
                for e in seen
                if isinstance(e, ModelInferenceIntent | ModelRoutingIntent)
            ]
        )

    assert reissues(seen_plain) > 0, "control: a plain 503 is asked again"
    assert reissues(seen_marked) == 0
