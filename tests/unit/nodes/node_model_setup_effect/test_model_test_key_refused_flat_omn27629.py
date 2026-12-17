# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A refused key in a model test says so (OMN-27629, 0.0.5 local test).

Seen live on 2026-12-17 at 03:45Z: ``onex models add openrouter --model <id>`` with a
key OpenRouter refuses printed "the test delegation exited with status 1". The run
knew the cause: its one stdout line carries the terminal flat under
``result.terminal_payload`` (no ``payload`` wrapper), ending ``returned_to_caller`` /
``every_rung_failed`` with the attempt's ``failure_class`` ``provider_auth_failed``,
and stderr holds only the one plain line, which no longer starts "onex delegate
failed: ". The typed reader leaves a refused key to the older readers, and none of
them read that shape.

Failure modes, listed before the change:
  K1  a refused key in the flat terminal reads as "exited with status 1".
  K2  the provider's own sentence (it can echo part of the key) reaches the reason.
  K3  the customer's line for it is not "<provider> refused this key."
  K4  a flat terminal that did not end on a refused key is called a refused key.
"""

from __future__ import annotations

import json

import pytest

from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup as hms

pytestmark = pytest.mark.unit

_PROVIDER_TEXT = "Incorrect API key provided: test-not-a-key-ECHOED"
_STDERR = (
    "No model answered: your OpenRouter key was refused. Replace it with onex "
    "models add openrouter, then run onex models test."
)


def _stdout(failure_class: str, http_status: int | None, error: str) -> str:
    """One ``onex delegate --json`` line, in the shape the 03:45Z run printed."""
    terminal = {
        "status": "failed",
        "terminal_failure_cause": "returned_to_caller",
        "terminal_failure_reason": "every_rung_failed",
        "attempts": [
            {
                "backend_id": "byok-openrouter",
                "failure_class": failure_class,
                "http_status": http_status,
                "error_message": error,
            }
        ],
    }
    return json.dumps(
        {
            "skill_name": "node_delegate_skill_orchestrator",
            "status": "failed",
            "exit_code": 1,
            "result": {"terminal_payload": terminal},
        }
    )


def test_k1_k2_a_refused_key_in_the_flat_terminal_is_named() -> None:
    out = _stdout(
        "provider_auth_failed",
        None,
        f"provider_key_rejected: the provider refused the key. {_PROVIDER_TEXT}",
    )

    reason = hms._failure_reason(out, _STDERR, 1)

    assert "exited with status" not in reason, reason
    assert reason.endswith("the provider refused the key"), reason
    assert "ECHOED" not in reason, reason
    assert "Incorrect API key" not in reason, reason


def test_k3_the_customer_line_is_the_provider_refused_this_key() -> None:
    out = _stdout("provider_auth_failed", 401, _PROVIDER_TEXT)

    said = plain_failure(
        hms._failure_reason(out, _STDERR, 1),
        label="OpenRouter",
        local=False,
        saved=False,
    )

    assert said == "OpenRouter refused this key.", said


@pytest.mark.parametrize(
    ("failure_class", "status", "error"),
    [
        ("model_unavailable", 503, "Service Unavailable"),
        ("rate_limited", 429, "Too Many Requests"),
        ("invalid_output", None, "the answer did not pass the gate"),
    ],
)
def test_k4_other_flat_failures_are_not_called_a_refused_key(
    failure_class: str, status: int | None, error: str
) -> None:
    reason = hms._failure_reason(_stdout(failure_class, status, error), _STDERR, 1)

    assert "refused the key" not in reason, reason
