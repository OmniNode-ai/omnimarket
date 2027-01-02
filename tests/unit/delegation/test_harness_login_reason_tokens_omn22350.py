# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A harness call that ends not_logged_in keeps which leg failed on its attempt record (OMN-22350).

The runner builds one reason per credential mode in free text, the error sanitizer
blanks that text, and the attempt record had no field for it. Each mode now leaves a
closed token. Exemplar: tests/unit/delegation/test_claude_harness_pool_logins_omn27099.py.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from omnibase_infra.utils import sanitize_error_string

from omnimarket.enums.enum_harness_login_reason import EnumHarnessLoginReason
from omnimarket.models.model_harness_backend_call import (
    ModelHarnessAttemptRecord,
    ModelHarnessRunReceipt,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_harness_delegation_dispatch import (
    terminal_from_result,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.handler_harness_backend_call import (
    HandlerHarnessBackendCall,
)
from tests.unit.delegation.harness_support_omn26219 import (
    AcceptAllGate,
    ListCostSink,
    ScriptedRunner,
    call_request,
    load_overlay,
    open_quota,
)
from tests.unit.delegation.test_claude_harness_pool_logins_omn27099 import (
    GOOD,
    LIMITED,
    SONNET,
    FakePool,
    fake_claude,
    runner,
    sonnet,
)

pytestmark = pytest.mark.unit

Reason = EnumHarnessLoginReason


def _refused(*reasons: EnumHarnessLoginReason) -> ModelHarnessRunReceipt:
    return ModelHarnessRunReceipt(
        wall_seconds=0.4,
        exit_cause="not_logged_in",
        detail="no usable Claude credential: free text that is not kept",
        login_reasons=reasons,
    )


async def test_each_mode_that_gave_no_login_leaves_its_token(tmp_path: Path) -> None:
    fake_claude(tmp_path)
    pool = FakePool({"acct-a": LIMITED, "acct-z": LIMITED})
    got = await runner(tmp_path, pool, ["subscription", "api_key", "pool"]).run(
        sonnet(), "p", 20
    )
    assert got.exit_cause == "not_logged_in"
    # Two refused pool logins are one token: no label reaches the record.
    assert got.login_reasons == (
        Reason.SUBSCRIPTION_LOGIN_UNUSABLE,
        Reason.KEYED_REF_UNDECLARED,
        Reason.POOL_LOGIN_UNUSABLE,
    )


async def test_an_undeclared_store_names_the_pool_leg(tmp_path: Path) -> None:
    fake_claude(tmp_path)
    pool = FakePool({"acct-b": GOOD}, declared=False)
    got = await runner(tmp_path, pool, ["pool"]).run(sonnet(), "p", 20)
    assert got.login_reasons == (Reason.POOL_STORE_UNDECLARED,)


async def test_the_attempt_record_and_terminal_keep_the_tokens() -> None:
    reasons = (Reason.SUBSCRIPTION_LOGIN_UNUSABLE, Reason.KEYED_UNRESOLVED)
    sink = ListCostSink()
    result = await HandlerHarnessBackendCall(
        quota=open_quota(),
        runner=ScriptedRunner([_refused(*reasons)]),
        gate=AcceptAllGate(),
        cost_sink=sink,
        overlay=load_overlay(),
    ).handle(call_request(pinned_backend_id=SONNET))

    assert sink.records[0].login_reasons == reasons
    # The record crosses the bus: it reads back with the same closed tokens.
    wire = sink.records[0].model_dump(mode="json")
    assert ModelHarnessAttemptRecord.model_validate(wire).login_reasons == reasons

    terminal = terminal_from_result(result)
    attempts = terminal["attempts"]
    assert isinstance(attempts, list)
    row = attempts[0]
    assert isinstance(row, dict)
    assert row["failure_class"] == "not_logged_in"
    for text in (str(row["error_message"]), str(terminal["error_message"])):
        assert "subscription_login_unusable" in text
        assert "keyed_unresolved" in text
        assert "free text" not in text
        assert sanitize_error_string(text) == text


@pytest.mark.parametrize("reason", list(Reason))
def test_every_token_survives_the_error_sanitizer(reason: Reason) -> None:
    message = f"harness call rejected; pinned: not_logged_in ({reason.value})"
    assert sanitize_error_string(message) == message


def test_a_record_without_tokens_serialises_as_before() -> None:
    record = ModelHarnessAttemptRecord(
        request_id=call_request().request_id,
        attempt=1,
        tier="harness",
        backend_id=SONNET,
        harness="claude",
        wall_seconds=1.0,
        exit_cause="completed",
        accepted=True,
    )
    assert "login_reasons" not in record.model_dump(mode="json")
