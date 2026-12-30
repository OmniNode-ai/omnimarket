# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Error chain: how a key could go to the wrong place or twice (OMN-28737).

Failure modes, written before the tests:

* The API in front forgets a check, or hands in a token of a machine, an ID
  token or no claims at all, and the node believes it.
* Two copies of the API answer two collects of one request at the same time.
  Both pass the first look and both hold the key when they mark the request.
* Somebody on onex's connection gives onex a request id with a tail. The page
  drops the tail and finds the real request, and the tail is searched until the
  code that onex shows is right for a swapped public key.
* A later change drops one rule: the code, the person, the fresh sign-in, the
  limit of wrong codes, the "no", the end of the time, the row lock, or the look
  at a replaced or disconnected key.
* The answer changes while a yes waits for the row, or the key while the mark does.
* The key list is slow, and the time ends between the check and the write of a yes.
* The key store's own error holds the key.
* A body cannot be read at all, and the person is told to try again.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi import Depends, HTTPException
from pydantic import ValidationError

from omnimarket.nodes.node_key_to_computer_effect.enums.enum_key_send_refusal import (
    EnumKeySendRefusal,
)
from omnimarket.nodes.node_key_to_computer_effect.handlers.handler_key_lock import (
    HandlerKeyLock,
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
    ModelKeyToComputerLimits,
    ModelKeyToComputerStart,
    ModelKeyToComputerStarted,
    ModelShowCall,
    ModelStartCall,
)
from omnimarket.nodes.node_key_to_computer_effect.protocols.protocol_key_to_computer_handlers import (
    KeySendRefusedError,
)
from tests.nodes.node_key_to_computer_effect.composition import (
    build_container,
    served,
)
from tests.nodes.node_key_to_computer_effect.support import (
    LIMITS,
    PLANTED,
    PROVIDER,
    SAVER,
    Computer,
    Database,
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


# --- the request id ------------------------------------------------------------

_ID = "0a1b2c3d-0000-4000-8000-00000000000e"
_BENT_IDS = [
    pytest.param(f"{_ID}#1", id="tail-after-a-hash"),
    pytest.param(f"{_ID}?1", id="tail-after-a-question-mark"),
    pytest.param(f"{_ID}\n", id="line-end"),
    pytest.param(_ID.upper(), id="capitals"),
    pytest.param(_ID.replace("-", ""), id="no-dashes"),
    pytest.param(f"{{{_ID}}}", id="braces"),
    pytest.param(f"urn:uuid:{_ID}", id="urn"),
    pytest.param("", id="empty"),
]


def _start_answer(**changes: object) -> ModelKeyToComputerStarted:
    return ModelKeyToComputerStarted.model_validate(
        {
            "request_id": _ID,
            "account_id": str(uuid4()),
            "environment": "dev",
            "collect_secret": "x" * 43,
            "expires_at": datetime.now(UTC),
            "ask_every_seconds": 5,
            **changes,
        }
    )


@pytest.mark.parametrize("bent", _BENT_IDS)
def test_there_is_no_code_for_a_bent_request_id(bent: str) -> None:
    """With a free tail the code could be searched until it fits a swapped public key."""
    assert HandlerKeyLock.code_for(_ID, bytes(range(32)))
    with pytest.raises(ValueError, match="request id"):
        HandlerKeyLock.code_for(bent, bytes(range(32)))


@pytest.mark.parametrize("bent", _BENT_IDS)
def test_the_start_answer_takes_no_bent_request_id(bent: str) -> None:
    assert _start_answer().request_id == _ID
    with pytest.raises(ValidationError, match="request_id"):
        _start_answer(request_id=bent)


async def test_the_page_finds_a_request_by_its_exact_id_only(
    host: Host, tmp_path: Path
) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    page, person = "/v1/tenants/me/key-to-computer/", {"authorization": "Bearer t"}
    async with served(host, account, tmp_path) as http:
        assert (await http.get(page + request_id, headers=person)).status_code == 200
        for bent in (
            f"{request_id}%231",
            request_id.upper(),
            request_id.replace("-", ""),
            f"urn:uuid:{request_id}",
        ):
            refused = await http.get(page + bent, headers=person)
            assert refused.json()["detail"]["code"] == "KEY_SEND_WRONG_FORM", bent


# --- the person's answer -------------------------------------------------------


def _answer(host: Host, call: ModelAnswerCall) -> EnumKeySendRefusal | None:
    """Why the answer was refused; ``None``: it was written."""
    try:
        HandlerKeyToComputerAnswer(build_container(host, LIMITS)).handle(call)
    except KeySendRefusedError as refused:
        return refused.code
    return None


async def _collect(host: Host, account: str, request_id: str, secret: str) -> object:
    """The status of a collect, or why it was refused."""
    try:
        got = await HandlerKeyToComputerCollect(build_container(host, LIMITS)).handle(
            ModelCollectCall(
                environment="dev",
                account=account,
                request_id=request_id,
                body=ModelKeyToComputerCollect(collect_secret=secret),
            )
        )
    except KeySendRefusedError as refused:
        return refused.code
    return got.status


def _approved(host: Host) -> tuple[str, str, str]:
    """An account, and a request with a yes: its id and its collect secret."""
    account, computer = host.account_with_key(), Computer()
    request_id, secret = _started(host, account, computer)
    code = code_of(request_id, computer.public)
    assert _answer(host, _yes(account, request_id, code, sign_in())) is None
    return account, request_id, secret


async def test_only_the_person_who_saved_the_key_can_answer_or_look(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    code, other = code_of(request_id, computer.public), sign_in(sub="somebody-else")
    refused = _answer(host, _yes(account, request_id, code, other))
    assert refused is EnumKeySendRefusal.NOT_YOUR_KEY
    with pytest.raises(KeySendRefusedError) as shown:
        HandlerKeyToComputerShow(build_container(host, LIMITS)).handle(
            ModelShowCall(
                environment="dev", account=account, request_id=request_id, claims=other
            )
        )
    assert shown.value.code is EnumKeySendRefusal.NOT_YOUR_KEY
    assert host.states() == ["waiting"]


async def test_the_fifth_wrong_code_ends_the_request(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    # The code that somebody else's public key would give is wrong as well.
    swapped = code_of(request_id, Computer().public)
    tries = [
        _answer(host, _yes(account, request_id, code, sign_in()))
        for code in (swapped, "", "BBBB-BBBB", "BBBB-BBBB", "BBBB-BBBB")
    ]
    assert tries == [EnumKeySendRefusal.WRONG_CODE] * 4 + [EnumKeySendRefusal.CLOSED]
    right = _yes(account, request_id, code_of(request_id, computer.public), sign_in())
    assert _answer(host, right) is EnumKeySendRefusal.CLOSED
    assert host.states() == ["closed"]


def test_a_limit_that_the_table_cannot_count_to_is_refused() -> None:
    """The table counts to 5. With a higher limit every later wrong code would be free."""
    with pytest.raises(ValidationError, match="wrong_codes"):
        ModelKeyToComputerLimits.model_validate(
            {**LIMITS.model_dump(), "wrong_codes": 6}
        )


@pytest.mark.parametrize(
    "seconds_ago",
    [
        pytest.param(605, id="too-old"),
        pytest.param(-120, id="in-the-future"),
        pytest.param(None, id="not-said"),
    ],
)
async def test_a_yes_needs_a_fresh_sign_in(host: Host, seconds_ago: int | None) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    code = code_of(request_id, computer.public)
    at = None if seconds_ago is None else int(time.time()) - seconds_ago
    old = _yes(account, request_id, code, sign_in(auth_time=at))
    assert _answer(host, old) is EnumKeySendRefusal.SIGN_IN_AGAIN
    # No try is lost, and the same call with a fresh sign-in is written.
    assert _answer(host, _yes(account, request_id, code, sign_in())) is None


async def test_the_claims_of_an_ended_token_are_no_person(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    code = code_of(request_id, computer.public)
    for end in (int(time.time()) - 1, "9999999999", True):
        call = _yes(account, request_id, code, sign_in(exp=end))
        assert _answer(host, call) is EnumKeySendRefusal.NEEDS_SIGN_IN
    assert host.states() == ["waiting"]


async def test_a_no_sends_nothing_and_stays_a_no(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, secret = _started(host, account, computer)
    code = code_of(request_id, computer.public)
    no = ModelAnswerCall(
        environment="dev",
        account=account,
        request_id=request_id,
        claims=sign_in(),
        # The right code is there, so only the word itself says no.
        body=ModelKeyToComputerAnswer(answer="no", code=code),
    )
    assert _answer(host, no) is None
    late = _yes(account, request_id, code, sign_in())
    assert _answer(host, late) is EnumKeySendRefusal.ANSWERED
    denied = await _collect(host, account, request_id, secret)
    assert (denied, host.key_reads) == (EnumKeySendRefusal.DENIED, [])


# --- the end of the time ---------------------------------------------------------


async def test_a_yes_after_the_end_is_not_written(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    code, old = code_of(request_id, computer.public), sign_in(auth_time=1)
    host.end_in(0)
    # Neither a new sign-in nor another code would help any more.
    for said, claims in ((code, sign_in()), (code, old), ("BBBB-BBBB", sign_in())):
        ended = _answer(host, _yes(account, request_id, said, claims))
        assert ended is EnumKeySendRefusal.EXPIRED
    assert host.states() == ["waiting"]


async def test_the_time_can_end_while_a_yes_waits_for_the_key_list(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    looks: list[None] = []

    def slow() -> None:
        looks.append(None)
        time.sleep(1.7)

    host.end_in(1.5)
    host.while_listing = slow
    yes = _yes(account, request_id, code_of(request_id, computer.public), sign_in())
    assert _answer(host, yes) is EnumKeySendRefusal.EXPIRED
    assert looks  # else the time was over before the look, and this proves nothing
    assert host.states() == ["waiting"]


async def test_nothing_is_sent_after_the_end(host: Host) -> None:
    account, request_id, secret = _approved(host)

    async def time_ends() -> None:
        host.end_in(0)

    host.while_reading = time_ends  # after the first look, before the mark
    ended = await _collect(host, account, request_id, secret)
    assert (ended, len(host.key_reads)) == (EnumKeySendRefusal.EXPIRED, 1)
    again = await _collect(host, account, request_id, secret)
    assert (again, len(host.key_reads)) == (EnumKeySendRefusal.EXPIRED, 1)
    assert host.states() == ["approved"]


# --- a key that is no longer the one ---------------------------------------------


def _replace(host: Host) -> None:
    host.replace_key()


def _disconnect(host: Host) -> None:
    host.disconnected.update(host.keys)


_GONE = [
    pytest.param(_replace, id="replaced"),
    pytest.param(_disconnect, id="disconnected"),
]


@pytest.mark.parametrize("gone", _GONE)
async def test_a_yes_to_a_key_that_is_gone_ends_the_request(
    host: Host, gone: Callable[[Host], None]
) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    gone(host)
    yes = _yes(account, request_id, code_of(request_id, computer.public), sign_in())
    assert _answer(host, yes) is EnumKeySendRefusal.KEY_CHANGED
    assert host.states() == ["closed"]


@pytest.mark.parametrize("gone", _GONE)
async def test_a_key_that_is_gone_after_the_yes_is_not_sent(
    host: Host, gone: Callable[[Host], None]
) -> None:
    account, request_id, secret = _approved(host)

    async def now() -> None:
        gone(host)

    host.while_reading = now  # after the first look, before the mark
    first = await _collect(host, account, request_id, secret)
    assert (first, len(host.key_reads)) == (EnumKeySendRefusal.KEY_CHANGED, 1)
    # It is gone already at the next first look, so the key store is not read again.
    second = await _collect(host, account, request_id, secret)
    assert (second, len(host.key_reads)) == (EnumKeySendRefusal.KEY_CHANGED, 1)
    assert host.states() == ["approved"]


# --- the row lock ------------------------------------------------------------------


@asynccontextmanager
async def _row_held(host: Host) -> AsyncIterator[Database]:
    """Another call has the row. The block ends when that call commits."""
    other = Database(host.dsn)
    other.begin()
    other.execute("SELECT 1 FROM tenant_key_to_computer_requests FOR UPDATE")
    try:
        yield other
    except BaseException:
        other.rollback()
        raise
    other.commit()


async def _until_somebody_waits(host: Host) -> None:
    async with asyncio.timeout(10):
        while not host.sql(
            "SELECT 1 FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock'"
        ):
            await asyncio.sleep(0.01)


async def test_a_yes_that_waited_for_the_row_sees_the_no_before_it(host: Host) -> None:
    account, computer = host.account_with_key(), Computer()
    request_id, _ = _started(host, account, computer)
    yes = _yes(account, request_id, code_of(request_id, computer.public), sign_in())
    async with _row_held(host) as other:
        waiting = asyncio.create_task(asyncio.to_thread(_answer, host, yes))
        await _until_somebody_waits(host)
        other.execute("UPDATE tenant_key_to_computer_requests SET state = 'denied'")
    assert await waiting is EnumKeySendRefusal.ANSWERED
    assert host.states() == ["denied"]


async def test_a_mark_that_waited_for_the_row_sees_the_new_key(host: Host) -> None:
    account, request_id, secret = _approved(host)
    async with _row_held(host):
        waiting = asyncio.create_task(_collect(host, account, request_id, secret))
        await _until_somebody_waits(host)
        host.replace_key()
    assert await waiting is EnumKeySendRefusal.KEY_CHANGED
    assert len(host.key_reads) == 1  # it had passed the first look


# --- the routes --------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        pytest.param(RuntimeError(f"no answer for {PLANTED}"), id="any-error"),
        pytest.param(HTTPException(502, detail=PLANTED), id="an-http-error"),
    ],
)
async def test_an_error_that_holds_the_key_is_in_no_answer_and_no_log(
    host: Host, tmp_path: Path, caplog: pytest.LogCaptureFixture, error: Exception
) -> None:
    caplog.set_level(logging.DEBUG)
    account, request_id, secret = _approved(host)

    async def fail() -> None:
        raise error

    host.while_reading = fail
    async with served(host, account, tmp_path) as http:
        refused = await http.post(
            f"/v1/tenants/me/key-to-computer/{request_id}/collect",
            headers={"x-api-key": "k"},
            json={"collect_secret": secret},
        )
    assert len(host.key_reads) == 1
    assert refused.json()["detail"]["code"] == "KEY_SEND_UNAVAILABLE"
    assert PLANTED not in refused.text
    assert "Key to computer failed" in caplog.text
    assert PLANTED not in caplog.text
    assert host.states() == ["approved"]


async def test_a_token_cannot_start_or_collect(host: Host, tmp_path: Path) -> None:
    account, request_id, secret = _approved(host)
    both = {"authorization": "Bearer t", "x-api-key": "k"}
    start = {
        "provider": PROVIDER,
        "public_key": b64(Computer().public),
        "computer_name": "desk",
    }
    async with served(host, account, tmp_path) as http:
        for headers in ({"authorization": "Bearer t"}, both):
            for path, body in (
                ("", start),
                (f"/{request_id}/collect", {"collect_secret": secret}),
            ):
                refused = await http.post(
                    f"/v1/tenants/me/key-to-computer{path}", headers=headers, json=body
                )
                assert refused.json()["detail"]["code"] == "KEY_SEND_NEEDS_CLOUD_KEY"
    assert (host.states(), host.key_reads) == (["approved"], [])


@pytest.mark.parametrize(
    "body",
    [
        pytest.param(b'{"collect_secret": "\xff"}', id="not-utf-8"),
        pytest.param(b"[" * 200_000, id="too-deep"),
        pytest.param(b"{", id="broken"),
    ],
)
async def test_a_body_that_cannot_be_read_has_the_wrong_form(
    host: Host, tmp_path: Path, caplog: pytest.LogCaptureFixture, body: bytes
) -> None:
    account, request_id, _ = _approved(host)
    async with served(host, account, tmp_path) as http:
        refused = await http.post(
            f"/v1/tenants/me/key-to-computer/{request_id}/collect",
            headers={"x-api-key": "k", "content-type": "application/json"},
            content=body,
        )
    assert refused.status_code == 422
    assert refused.json()["detail"]["code"] == "KEY_SEND_WRONG_FORM"
    assert refused.headers["cache-control"] == "no-store"
    assert "Key to computer failed" not in caplog.text


async def test_a_refusal_of_the_api_itself_goes_out_as_it_is(
    host: Host, tmp_path: Path
) -> None:
    """What the API hands in as its check of a cloud key may refuse by itself."""

    def refuse() -> None:
        raise HTTPException(401, detail="Who are you?", headers={"x-why": "key"})

    account = host.account_with_key()
    async with served(host, account, tmp_path, cloud_key=[Depends(refuse)]) as http:
        refused = await http.post(
            f"/v1/tenants/me/key-to-computer/{uuid4()}/collect",
            headers={"x-api-key": "k"},
            json={"collect_secret": "x" * 43},
        )
    assert (refused.status_code, refused.json()) == (401, {"detail": "Who are you?"})
    assert refused.headers["cache-control"] == "no-store"
    assert refused.headers["x-why"] == "key"


async def test_a_second_ask_does_not_say_that_a_key_was_sent(
    host: Host, tmp_path: Path
) -> None:
    """The mark can be written and its answer lost. Then no key has left."""
    account, request_id, secret = _approved(host)
    assert await _collect(host, account, request_id, secret) == "sent"
    async with served(host, account, tmp_path) as http:
        again = await http.post(
            f"/v1/tenants/me/key-to-computer/{request_id}/collect",
            headers={"x-api-key": "k"},
            json={"collect_secret": secret},
        )
    assert again.json()["detail"] == {
        "code": "KEY_SEND_USED",
        "message": "This request is used up. Start again in onex.",
    }
