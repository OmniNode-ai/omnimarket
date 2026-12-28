# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27977: ``inference_posts`` and ``file_tool_calls`` are declared, not dropped.

The consumer-first release decoded both keys and threw them away, so a
producer could emit them before every consumer knew them. With the fields
declared, a key still on a forthcoming list would be stripped by the
before-validator and the field would always read its default: an unpriced
call would look like one whose provenance was never reported. These tests
fail if either key is dropped on decode.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.delegation.wire import model_delegate_skill_response
from omnimarket.models.delegation.wire.model_delegate_skill_response import (
    ModelDelegateSkillAttemptRecord,
)

pytestmark = pytest.mark.unit

_ATTEMPT = {
    "tier": "local",
    "backend_id": "local-heavy-reasoning",
    "model_id": "m-1",
    "quality_gate_passed": True,
    "attempt_id": "3d65ce02-e65b-5859-95d7-64641a018ad0",
    "attempt_kind": "first_try",
}

_FILE_TOOL_CALLS = [{"name": "list_dir", "path": ".", "ok": True, "error": None}]


@pytest.mark.parametrize("value", [2])
def test_an_attempt_keeps_the_inference_posts_it_was_sent(value: int) -> None:
    record = ModelDelegateSkillAttemptRecord.model_validate(
        _ATTEMPT | {"inference_posts": value}
    )
    assert record.model_dump(mode="json")["inference_posts"] == value


def test_an_attempt_keeps_the_file_tool_calls_it_was_sent() -> None:
    record = ModelDelegateSkillAttemptRecord.model_validate(
        _ATTEMPT | {"file_tool_calls": _FILE_TOOL_CALLS}
    )
    dumped = record.model_dump(mode="json")
    assert dumped["file_tool_calls"] == _FILE_TOOL_CALLS


def test_an_attempt_that_sent_neither_dumps_neither() -> None:
    record = ModelDelegateSkillAttemptRecord.model_validate(_ATTEMPT)
    dumped = record.model_dump(mode="json")
    assert "inference_posts" not in dumped
    assert "file_tool_calls" not in dumped


def test_neither_key_is_on_the_forthcoming_list() -> None:
    assert (
        "inference_posts" not in model_delegate_skill_response._FORTHCOMING_ATTEMPT_KEYS
    )
    assert (
        "file_tool_calls" not in model_delegate_skill_response._FORTHCOMING_ATTEMPT_KEYS
    )


def test_a_non_integer_inference_posts_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelDelegateSkillAttemptRecord.model_validate(
            _ATTEMPT | {"inference_posts": "two"}
        )


def test_any_other_unknown_key_is_still_refused() -> None:
    with pytest.raises(ValidationError, match=r"extra_forbidden|Extra inputs"):
        ModelDelegateSkillAttemptRecord.model_validate(_ATTEMPT | {"usage": "x"})
