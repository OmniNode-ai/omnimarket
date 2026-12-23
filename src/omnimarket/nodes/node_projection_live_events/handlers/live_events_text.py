# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27474 AC41: the prompt, answer and model text the live-events feed never stores.

``live_events`` is platform-wide with no tenant column, so ``ModelLiveEvent.from_raw``
stores each payload only after ``without_text`` has removed these fields at any depth.
"""

from __future__ import annotations

import re
from typing import Any

# OMN-27474 AC41: fields that carry what was asked, what was answered, or model text quoting the answer. The table is
# platform-wide with no tenant column, so none of them is ever stored, at any depth. The set is the egress scrub's
# never-retained set (omnibase_infra OMN-19439, MD-42) plus the system prompt, chat messages and the task text, and
# (review of omnimarket#8512) every other field on the subscribed delegation topics that carries the user's words or
# model text: the packed context, acceptance criteria, failure reasons, rule details, repair prompt, validated output
# and the response contract.
_NEVER_STORED_TEXT_FIELDS = frozenset(
    {
        "prompt_text",
        "prompt",
        "system_prompt",
        "user_prompt",
        "messages",
        "task_description",
        "response",
        "response_text",
        "content",
        "answer",
        "completion",
        "output_text",
        "error_message",
        "reasoning_preamble",
        "acceptance_detail",
        "response_contract_evidence",
        "budget_evidence",
        "quality_gates_failed",
        "failed_acceptance_criteria",
        "secret_ref",
        "context_pack",
        "acceptance_criteria",
        "failure_reason",
        "failure_reasons",
        "terminal_failure_reason",
        "contract_failure_reasons",
        "abort_reason",
        "detail",
        "repair_prompt",
        "validated_output",
        "response_contract",
        "response_contract_instruction",
        "response_format",
        "output",
        "text",
        "instructions",
    }
)

# A field no list names yet is still dropped when its name says it holds prompt, answer or failure text. A number or
# a flag under such a name (prompt_tokens, has_prompt) is a count, never text, and is kept.
_TEXT_FIELD_NAME = re.compile(
    r"prompt|_text$|_content$|_output$|failure_reason|_instructions?$|criteria",
    re.IGNORECASE,
)


def _is_text_field(key: str, value: Any) -> bool:
    if key in _NEVER_STORED_TEXT_FIELDS:
        return True
    if value is None or isinstance(value, (bool, int, float)):
        return False
    return bool(_TEXT_FIELD_NAME.search(key))


def without_text(value: Any) -> Any:
    """``value`` with every never-stored text field removed, at any depth (OMN-27474 AC41)."""
    if isinstance(value, dict):
        return {
            key: without_text(item)
            for key, item in value.items()
            if not _is_text_field(str(key), item)
        }
    if isinstance(value, (list, tuple)):
        return [without_text(item) for item in value]
    return value
