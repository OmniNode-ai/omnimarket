# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused backend pin tells the caller why, after the error sanitizer (OMN-27892).

The refusal is the one ``delta`` raises over the shipped configs. Both sanitizer
entry points are applied: the string form and the exception form the runtime
boundary publishes.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from omnibase_infra.errors import ProtocolConfigurationError
from omnibase_infra.utils.util_error_sanitization import (
    sanitize_error_message,
    sanitize_error_string,
)

from omnimarket.nodes.node_delegation_orchestrator.models.model_delegation_request import (
    ModelDelegationRequest,
)
from omnimarket.nodes.node_delegation_routing_reducer.handlers import (
    handler_delegation_routing as routing,
)

_REDACTED = "[REDACTED - potentially sensitive data]"


def _refusal(backend_id: str) -> ProtocolConfigurationError:
    request = ModelDelegationRequest(
        correlation_id=uuid4(),
        task_type="document",
        prompt="Summarize this.",
        emitted_at=datetime.now(UTC),
        backend_id=backend_id,
    )
    with pytest.raises(ProtocolConfigurationError) as raised:
        routing.delta(request)
    return raised.value


@pytest.mark.unit
@pytest.mark.parametrize("backend_id", ["made-up-rung", "another-made-up-rung"])
def test_refused_pin_reaches_the_caller_with_code_name_and_reason(
    backend_id: str,
) -> None:
    error = _refusal(backend_id)

    for shown in (sanitize_error_string(str(error)), sanitize_error_message(error)):
        assert _REDACTED not in shown
        assert "backend_pin_refused" in shown
        assert f"backend_id='{backend_id}'" in shown
        assert "exclusion=backend_not_in_routing_tiers" in shown


@pytest.mark.unit
def test_refused_pin_carrying_a_value_is_still_redacted() -> None:
    # Assembled at run time so that no value-shaped literal sits in the file.
    value = "-".join(("sk", "ant", "a1b2c3d4" * 4))
    error = _refusal(value)

    for shown in (sanitize_error_string(str(error)), sanitize_error_message(error)):
        assert _REDACTED in shown
        assert value not in shown
