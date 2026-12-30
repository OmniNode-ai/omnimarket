# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Error chain: how a key could go to the wrong place or twice (OMN-28737).

Failure modes, written before the tests:

* The API in front forgets a check, or hands in a token of a machine, an ID
  token or no claims at all, and the node believes it.
* Two copies of the API answer two collects of one request at the same time.
  Both pass the first look and both hold the key when they mark the request.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import uuid4

import pytest

from omnimarket.nodes.node_key_to_computer_effect.enums.enum_key_send_refusal import (
    EnumKeySendRefusal,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_to_computer import (
    HandlerKeyToComputerAnswer,
    HandlerKeyToComputerCollect,
    HandlerKeyToComputerShow,
    HandlerKeyToComputerStart,
)
from omnimarket.nodes.node_key_to_computer_effect.models.model_key_to_computer import (
    ModelAnswerCall,
    ModelCollectCall,
    ModelKeyToComputerAnswer,
    ModelKeyToComputerCollect,
    ModelKeyToComputerCollected,
    ModelKeyToComputerStart,
    ModelShowCall,
    ModelStartCall,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    KeySendRefusedError,
)
from tests.nodes.node_key_to_computer_effect.composition import build_container
from tests.nodes.node_key_to_computer_effect.support import (
    LIMITS,
    PLANTED,
    PROVIDER,
    SAVER,
    Computer,
    Host,
    b64,
    code_of,
    sign_in,
)

pytestmark = pytest.mark.integration


def _started(host: Host, account: str, computer: Computer) -> tuple[str, str]:
    started = HandlerKeyToComputerStart(build_container(host, LIMITS)).handle(
        ModelStartCall(
            environment="dev",
            account=account,
            body=ModelKeyToComputerStart(
                provider=PROVIDER,
                public_key=b64(computer.public),
                computer_name="desk",
            ),
        )
    )
    return started.request_id, started.collect_secret


def _yes(account: str, request_id: str, code: str, claims: Any) -> ModelAnswerCall:
    return ModelAnswerCall(
        environment="dev",
        account=account,
        request_id=request_id,
        claims=claims,
        body=ModelKeyToComputerAnswer(answer="yes", code=code),
    )


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param({}, id="no-claims"),
        pytest.param({"sub": SAVER}, id="only-a-subject"),
        pytest.param(sign_in(typ=None), id="no-type"),
        pytest.param(sign_in(typ="ID"), id="id-token"),
        pytest.param(sign_in(exp=None), id="no-end"),
        pytest.param(sign_in(azp="tenant-acme-client"), id="machine-named-so"),
        pytest.param(sign_in(sub=None, email=SAVER), id="email-instead-of-subject"),
        pytest.param(sign_in(sub=""), id="empty-subject"),
    ],
)
async def test_the_node_itself_refuses_without_a_verified_person(
    host: Host, claims: dict[str, Any]
) -> None:
    """The code is right and the key is there: only the claims are not a person's."""
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    code = code_of(request_id, computer.public)
    before = host.database_uses
    with pytest.raises(KeySendRefusedError) as answered:
        HandlerKeyToComputerAnswer(build_container(host, LIMITS)).handle(
            _yes(account, request_id, code, claims)
        )
    with pytest.raises(KeySendRefusedError) as shown:
        HandlerKeyToComputerShow(build_container(host, LIMITS)).handle(
            ModelShowCall(
                environment="dev", account=account, request_id=request_id, claims=claims
            )
        )
    for refused in (answered, shown):
        assert refused.value.code is EnumKeySendRefusal.NEEDS_SIGN_IN
    assert host.database_uses == before
    assert host.key_reads == []
    # The control: the same call with a person's claims is written.
    HandlerKeyToComputerAnswer(build_container(host, LIMITS)).handle(
        _yes(account, request_id, code, sign_in())
    )
    assert host.sql(
        "SELECT state, answered_by_sub FROM tenant_key_to_computer_requests"
    ) == [("approved", SAVER)]


async def test_two_collects_at_the_same_time_cannot_both_get_the_key(
    host: Host,
) -> None:
    """Both calls hold the key before either marks the request, so only the database decides."""
    account, computer = host.account_with_key(), Computer()
    for _ in range(5):
        request_id, secret = _started(host, account, computer)
        HandlerKeyToComputerAnswer(build_container(host, LIMITS)).handle(
            _yes(account, request_id, code_of(request_id, computer.public), sign_in())
        )
        host.key_reads.clear()
        host.while_reading = asyncio.Barrier(2).wait
        call = ModelCollectCall(
            environment="dev",
            account=account,
            request_id=request_id,
            body=ModelKeyToComputerCollect(collect_secret=secret),
        )
        copies = [
            HandlerKeyToComputerCollect(build_container(host, LIMITS)) for _ in range(2)
        ]
        ends = await asyncio.wait_for(
            asyncio.gather(*(c.handle(call) for c in copies), return_exceptions=True),
            timeout=30,
        )
        assert len(host.key_reads) == 2  # else this test proves nothing
        sent = [e for e in ends if isinstance(e, ModelKeyToComputerCollected)]
        refused = [e for e in ends if isinstance(e, KeySendRefusedError)]
        assert [e.status for e in sent] == ["sent"]
        assert [e.code for e in refused] == [EnumKeySendRefusal.USED]
        assert PLANTED not in repr(ends)


async def test_a_collect_with_another_secret_or_account_finds_nothing(
    host: Host,
) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, secret = _started(host, account, computer)
    HandlerKeyToComputerAnswer(build_container(host, LIMITS)).handle(
        _yes(account, request_id, code_of(request_id, computer.public), sign_in())
    )
    for whose, said in ((account, "x" * 43), (str(uuid4()), secret)):
        with pytest.raises(KeySendRefusedError) as refused:
            await HandlerKeyToComputerCollect(build_container(host, LIMITS)).handle(
                ModelCollectCall(
                    environment="dev",
                    account=whose,
                    request_id=request_id,
                    body=ModelKeyToComputerCollect(collect_secret=said),
                )
            )
        assert refused.value.code is EnumKeySendRefusal.NOT_FOUND
    assert host.key_reads == []
