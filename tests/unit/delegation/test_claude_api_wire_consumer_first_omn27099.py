# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27099: the ordered-credential keys reach the wire consumer-first.

The Wire Compatibility Gate decodes every key the working tree can emit with the
omnimarket tag omniclaude pins, whose models forbid extras. So this change does
not declare a new key on a wire model:

* ``credential_refs`` and ``inference_protocol`` are backend ROW fields the
  loader lifts off before the wire config validates, like ``placement``.
* ``credential_slot`` and ``credential_slots_tried`` are accepted and dropped by
  the terminal (step 1 of 2); a later change declares them once omniclaude's pin
  carries this consumer, the OMN-19996 / OMN-22474 order.
"""

from __future__ import annotations

import pytest

from omnimarket.adapters.llm.bifrost.config_loader_bifrost_delegation import (
    _incomplete_fields,
)
from omnimarket.models.delegation.model_claude_api_overlay import ModelClaudeApiOverlay
from omnimarket.models.delegation.model_delegation_backend_placement import (
    LIFTED_BACKEND_ROW_FIELDS,
)
from omnimarket.models.delegation.wire import model_delegate_skill_response
from omnimarket.models.delegation.wire.model_bifrost_delegation_config import (
    ModelDelegationBackendConfig,
)
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillCompleted,
    ModelDelegateSkillFailed,
    ModelDelegateSkillResponse,
)

pytestmark = pytest.mark.unit

_LIFTED = ("credential_refs", "credential_workspace_ids", "inference_protocol")
_FORTHCOMING = ("credential_slot", "credential_slots_tried")
_TERMINALS = (
    (ModelDelegateSkillResponse, "completed"),
    (ModelDelegateSkillCompleted, "completed"),
    (ModelDelegateSkillFailed, "failed"),
)


def _overlay_backends() -> list[dict[str, object]]:
    overlay = ModelClaudeApiOverlay.model_validate(
        {
            "backends": [
                {
                    "backend_id": "claude-api-fable",
                    "model_name": "claude-fable-5-2",
                    "endpoint_url": "https://api.anthropic.com/v1/messages",
                    "tier": "frontier_api",
                    "timeout_ms": 600000,
                    "max_tokens": 64000,
                    "capabilities": ["reasoning"],
                    "keys": [
                        {"key_ref": "llm.anthropic.api_key_1", "workspace_id": "w1"}
                    ],
                }
            ]
        }
    )
    return overlay.backend_rows()


@pytest.mark.parametrize("key", _LIFTED)
def test_claude_api_wire_a_lifted_backend_key_is_not_a_wire_config_field(
    key: str,
) -> None:
    assert key not in ModelDelegationBackendConfig.model_fields
    assert key in LIFTED_BACKEND_ROW_FIELDS


def test_claude_api_wire_the_overlay_backends_still_validate() -> None:
    entries = _overlay_backends()
    assert {e["backend_id"] for e in entries} >= {"claude-api-fable"}
    for entry in entries:
        assert _incomplete_fields(entry) == []


@pytest.mark.parametrize(("terminal", "status"), _TERMINALS)
@pytest.mark.parametrize("key", _FORTHCOMING)
def test_claude_api_wire_a_terminal_accepts_the_slot_keys_without_declaring_them(
    terminal: type[ModelDelegateSkillResponse], status: str, key: str
) -> None:
    assert key not in terminal.model_fields
    assert key in model_delegate_skill_response._FORTHCOMING_TERMINAL_KEYS
    decoded = terminal.model_validate(
        {
            "status": status,
            "correlation_id": "3d65ce02-e65b-5859-95d7-64641a018ad0",
            "task_type": "research",
            key: [{"slot": 2}],
        }
    )
    assert key not in decoded.model_dump(mode="json")
