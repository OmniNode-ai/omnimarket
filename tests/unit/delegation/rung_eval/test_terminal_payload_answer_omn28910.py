# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The transport reads the answer where a deployed-lane delegation puts it (OMN-28910)."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from datetime import date

import pytest

from omnimarket.delegation.rung_eval.models import (
    EnumRungEvalStatus,
    ModelRungEvalCase,
    ModelRungSpec,
)
from omnimarket.delegation.rung_eval.runner import PinnedDelegateTransport, run_night

pytestmark = pytest.mark.unit

_TENANT = "dogfood-tenant"
_REF = "cred_dogfood_openrouter_0123456789abcdef0123456789abcdef"
_RUNG = ModelRungSpec(rung_id="local-a", kind="local")


def _stdout(payload: Mapping[str, object]) -> str:
    """The shape ``onex delegate --json --locus deployed-lane`` prints."""
    receipt = {
        "skill_name": "node_delegate_skill_orchestrator",
        "status": "success",
        "result": {
            "workflow_result": "completed",
            "exit_code": 0,
            "terminal_payload": {
                "payload": dict(payload),
                "event_type": "omnimarket.delegate-skill-completed",
            },
            "handler_result": None,
        },
    }
    return f"a log line\n{json.dumps(receipt)}\n"


def _payload(**over: object) -> dict[str, object]:
    base: dict[str, object] = {
        "status": "completed",
        "response": "an answer",
        "model_name": "a-model",
        "metrics": {"latency_ms": 321},
    }
    return {**base, **over}


def _transport(
    stdout: str, environ: Mapping[str, str] | None = None
) -> PinnedDelegateTransport:
    def delegate(
        argv: Sequence[str], stdin: str, env: Mapping[str, str]
    ) -> tuple[int, str, str]:
        return 0, stdout, ""

    return PinnedDelegateTransport(
        run=delegate,
        environ=environ or {},
        rung_backends={_RUNG.rung_id: "backend-a"},
    )


def test_the_answer_of_a_deployed_lane_receipt_is_read() -> None:
    result = _transport(_stdout(_payload())).complete(_RUNG, "a prompt")

    assert result.text == "an answer"
    assert result.model_id == "a-model"
    assert result.latency_ms == 321


def test_an_answered_call_is_graded_and_not_recorded_as_an_error() -> None:
    case = ModelRungEvalCase(
        case_id="one",
        task_class="classification",
        prompt="a prompt",
        answer_key={"repo#1": "YES"},
    )
    rows = run_night(
        date(2026, 10, 26),
        [_RUNG],
        [case],
        _transport(_stdout(_payload(response="repo#1 | YES"))),
    )

    assert [row.status for row in rows] == [EnumRungEvalStatus.PASSED]


def test_the_tenant_proof_is_read_from_the_same_payload() -> None:
    rung = ModelRungSpec(
        rung_id="cloud-a",
        kind="cloud",
        backend_id_env="CLOUD_BACKEND",
        tenant_env="CLOUD_TENANT",
    )
    environ = {"CLOUD_BACKEND": "backend-a", "CLOUD_TENANT": _TENANT}
    stdout = _stdout(_payload(tenant_id=_TENANT, secret_ref=_REF))

    result = _transport(stdout, environ).complete(rung, "a prompt")

    assert (result.tenant_id, result.credential_ref) == (_TENANT, _REF)


def test_a_receipt_with_no_answer_anywhere_is_refused() -> None:
    payload = _payload()
    del payload["response"]

    with pytest.raises(ValueError, match="no receipt with a response"):
        _transport(_stdout(payload)).complete(_RUNG, "a prompt")
