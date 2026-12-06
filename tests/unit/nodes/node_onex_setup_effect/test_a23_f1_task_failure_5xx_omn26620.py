# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, fixer f1, item 3: a failed task's cause words.

Failure modes: a 500/503 said as "the provider refused it" with "press t on
Models"; an onex-side failure (unhandled_error, a traceback) blamed on a model.
"""

from __future__ import annotations

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_task_failure import task_failure
from omnimarket.nodes.node_onex_setup_effect.cli_tui import _say

_SERVER = "The task did not run: the provider had an error. Try again later."
_ONEX = (
    "The task did not run: onex hit a problem running the task. Run /doctor, "
    "then try again."
)


@pytest.mark.parametrize(
    "raw",
    [
        "provider_error: provider HTTP 503 Service Unavailable for https://x.example/v1",
        "Server error '500 Internal Server Error' for url 'https://x.example/v1'",
        "Error code: 502 - bad gateway",
    ],
)
def test_a_5xx_is_the_providers_error_not_a_refusal(raw: str) -> None:
    said = task_failure(raw, "m", _say)
    assert said == _SERVER
    assert "refused" not in said
    assert "press t" not in said.lower()


@pytest.mark.parametrize(
    "raw",
    [
        "unhandled_error: KeyError: 'backend'",
        "Traceback (most recent call last):\n  File \"x.py\", line 1\nKeyError: 'a'",
    ],
)
def test_an_onex_fault_does_not_blame_a_model(raw: str) -> None:
    said = task_failure(raw, "m", _say)
    assert said == _ONEX
    assert "no model finished" not in said


def test_a_refused_key_is_still_the_key_line() -> None:
    said = task_failure("Error code: 401 - Incorrect API key", "m", _say)
    assert "Providers" in said
