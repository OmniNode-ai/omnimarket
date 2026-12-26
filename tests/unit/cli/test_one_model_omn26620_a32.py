# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Someone who set up one model, and what a second one changes (OMN-26620 AC209, AC211).

Failure modes, listed before the code:

O1  the only model is cut off early: time is kept for a model that does not exist
O2  with a second model the first one uses up all the time, and the second gets no turn
O3  the last model that is left is cut off early, or is not asked at all
O4  a model that is off counts as one that can take over
O5  after an outage every task is refused for five minutes, though the server is back
O6  with a second model every task first waits for the server that is off
O7  servers that stay off hold each task for long, or are used although they are off
O8  on OmniNode's own computers, which have more models than those set up in onex, every
    task asks a server that is off
O9  a key counts as a model that can take over a follow-up, although its provider may not
    get the answers before it: after an outage follow-ups are refused for five minutes, and
    time is kept back for it
O10 a key counts as a model that can take over although "own models only" is switched on:
    after an outage every task is refused for five minutes
O11 a model is asked when no time is left: it gets its server's own long limit, and the task
    is stopped from outside in the middle of the answer
"""

from __future__ import annotations

import asyncio
import json
import socket
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from omnimarket.handlers import task_context
from omnimarket.handlers.delegation_model_scope import write_model_scope
from omnimarket.handlers.routing import local_byok_route
from omnimarket.nodes.node_delegate_skill_orchestrator.ports import (
    port_local_delegation_dispatch as port_mod,
)
from omnimarket.nodes.node_delegate_skill_orchestrator.ports.port_local_delegation_dispatch import (
    LocalDelegationDispatchPort,
)
from omnimarket.nodes.node_llm_delegation_call_effect import (
    ModelLlmDelegationCallRequest,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG
from tests.unit.cli.test_local_failed_skip_omn26620 import (
    _A,
    _B,
    _KEY_MODEL,
    _dispatch,
    _Effect,
    _key,
    _models,
    _Pinned,
    _test_local,
    _two_models,
    pinned,
    server,
    state,
)
from tests.unit.cli.test_local_recheck_omn26620 import (
    _LOCAL_URL_DEFAULTS,
    _declare,
    _Server,
    fake,
)

pytestmark = pytest.mark.unit

__all__ = ["fake", "pinned", "pytestmark", "server", "state"]

#: How long the whole task may take, in seconds.
_LIMIT = 240


def _answers_of(base: str) -> task_context.TaskContext:
    """A follow-up to an answer of the server at ``base``."""
    return task_context.TaskContext(
        earlier=(task_context.Exchange("What does add do?", "It adds two numbers."),),
        answered_at=task_context.server_in(base),
    )


def _one_model(server: str) -> None:
    added = _models("add", "local", "--url", server, "--model", _A)
    assert added.exit_code == 0, added.output


def _times(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    pin: str | None = None,
    off: Sequence[str] = (),
) -> list[tuple[str, float]]:
    """The models one task asks, and the seconds each one is given. None of them answers:
    those named in ``off`` fail within a second, the others use up what they are given.
    """
    now = [1000.0]
    given: list[tuple[str, float]] = []

    async def no_answer(
        _handler: object,
        request: ModelLlmDelegationCallRequest,
        *,
        timeout_seconds: float,
    ) -> object:
        given.append((request.model_id, timeout_seconds))
        now[0] += 1 if request.model_id in off else timeout_seconds
        raise TimeoutError

    monkeypatch.setattr(port_mod, "_ladder_clock", lambda: now[0])
    monkeypatch.setattr(
        port_mod, "_run_effect_handler_with_killable_timeout", no_answer
    )
    port = LocalDelegationDispatchPort(
        effect_handler=lambda request: pytest.fail(f"asked {request.model_id}"),
        evidence_db_path=tmp_path / "delegation.sqlite",
        effect_process_boundary=True,
    )
    result = asyncio.run(
        port.dispatch(
            prompt="explain the tradeoff",
            task_type="research",
            correlation_id=uuid4(),
            max_tokens=256,
            source_file_path=None,
            source_session_id=None,
            wait=True,
            execution_timeout_seconds=_LIMIT,
            terminal_delivery_margin_seconds=60,
            quality_contract_mode="extend_task_class",
            acceptance_criteria=(),
            tenant_id=None,
            backend_id=pin,
        )
    )
    assert result["status"] == "failed", result
    assert now[0] <= 1000 + _LIMIT, "the task went on after its time was over"
    return given


def test_ac209_the_only_model_gets_the_whole_time(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O1."""
    _one_model(server)

    assert _times(monkeypatch, tmp_path) == [(_A, float(_LIMIT))]


def test_ac209_the_only_model_of_a_key_gets_as_much_as_when_it_is_asked_by_name(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O1: a provider's model keeps the provider's own limit, and nothing is taken from it."""
    _key()
    named = _times(monkeypatch, tmp_path, pin="byok-openrouter")

    assert _times(monkeypatch, tmp_path)[0] == named[0]


def test_ac209_with_two_models_the_second_still_gets_its_turn(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O2, O3: and what the first one leaves is all for the last one."""
    _two_models(server)

    (first, given), (second, rest) = _times(monkeypatch, tmp_path)

    assert (first, second) == (_A, _B)
    assert 0 < given < _LIMIT
    assert rest == _LIMIT - given
    assert rest >= 30, "too short for an answer"


def _models_of(server: str, count: int) -> list[str]:
    names = [f"model-{number}" for number in range(count)]
    for name in names:
        added = _models("add", "local", "--url", server, "--model", name)
        assert added.exit_code == 0, added.output
    return names


def test_ac209_of_four_models_the_later_ones_get_a_turn_too(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O2, O3: the first keeps half of the time, however many there are."""
    names = _models_of(server, 4)

    asked = _times(monkeypatch, tmp_path)

    assert [model for model, _ in asked] == names
    assert asked[0][1] >= _LIMIT / 2 - 2, asked
    assert all(seconds >= 25 for _, seconds in asked), asked


def test_ac209_of_twelve_models_none_is_asked_without_time(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O11: all of them are silent, and one task has no time for twelve turns."""
    names = _models_of(server, 12)

    asked = _times(monkeypatch, tmp_path)

    assert [model for model, _ in asked] == names[: len(asked)]
    assert asked[0][1] >= _LIMIT / 2 - 2, asked
    assert all(seconds >= 25 for _, seconds in asked), asked


@pytest.mark.parametrize("off", [0, 1, 2])
def test_ac209_the_fourth_model_is_asked_when_one_before_it_is_off(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    off: int,
) -> None:
    """O2: whichever of the three it is."""
    names = _models_of(server, 4)

    asked = _times(monkeypatch, tmp_path, off=[names[off]])

    assert [model for model, _ in asked] == names
    silent = [seconds for model, seconds in asked if model != names[off]]
    assert all(seconds > 40 for seconds in silent), asked


def test_ac209_of_twelve_models_the_last_gets_what_the_others_left(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O3: moving on to the next own model is not counted as an escalation."""
    names = _models_of(server, 12)

    asked = _times(monkeypatch, tmp_path, off=names[:-1])

    assert [model for model, _ in asked] == names
    assert asked[-1][1] == _LIMIT - len(names[:-1])


def test_ac209_a_model_the_person_left_out_takes_no_time(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O4: with "own models only" switched on the key's model never answers."""
    _one_model(server)
    _key()
    write_model_scope("local")

    assert _times(monkeypatch, tmp_path) == [(_A, float(_LIMIT))]


def test_ac209_a_provider_that_may_not_get_a_follow_up_takes_no_time(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O9: the test after this one is the same without the answers."""
    _one_model(server)
    _key()
    monkeypatch.setattr(task_context, "given", lambda: _answers_of(server))

    assert _times(monkeypatch, tmp_path) == [(_A, float(_LIMIT))]


def test_ac209_a_key_after_an_own_model_still_gets_its_turn(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O2."""
    _one_model(server)
    _key()

    asked = _times(monkeypatch, tmp_path)

    assert [model for model, _ in asked[:2]] == [_A, _KEY_MODEL]
    assert asked[0][1] < _LIMIT
    assert sum(seconds for _, seconds in asked) <= _LIMIT


def test_ac209_a_model_that_is_off_takes_no_time_from_the_other(
    server: str,
    pinned: _Pinned,
    state: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O4."""
    _two_models(server)
    _test_local(pinned, "local-url")

    assert _times(monkeypatch, tmp_path) == [(_B, float(_LIMIT))]


@pytest.fixture
def off_and_on(fake: _Server) -> _Server:
    """A server that lists its model only while it is on."""
    fake.models = []
    return fake


def _only(state: Path, base: str, *, also_ready: bool = False) -> None:
    """The one model of ``base``, off since ten seconds; or that and a second, ready one."""
    _declare(state, base, failed_at=datetime.now(UTC) - timedelta(seconds=10))
    if not also_ready:
        overlay = state / "bifrost_overrides.yaml"
        rows = yaml.safe_load(overlay.read_text("utf-8"))
        rows["backends"] = rows["backends"][:1]
        overlay.write_text(yaml.safe_dump(rows), encoding="utf-8")
        tests = state / "model_tests.json"
        kept = {"local:local-url": json.loads(tests.read_text())["local:local-url"]}
        tests.write_text(json.dumps(kept), encoding="utf-8")


def test_ac211_the_next_task_asks_the_only_model_again_at_once(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O5, O7: off for one task, on again for the next one, seconds later."""
    _only(state, off_and_on.base)
    effect = _Effect()

    began = time.monotonic()
    refused = _dispatch(monkeypatch, tmp_path, effect)
    assert refused["status"] == "failed", refused
    assert effect.calls == []
    assert off_and_on.asked == ["/v1/models"]
    assert time.monotonic() - began < 20

    off_and_on.models = [_A]
    done = _dispatch(monkeypatch, tmp_path, effect)
    assert effect.calls == [_A], done
    assert done["status"] == "completed", done


def test_ac211_several_servers_that_are_off_hold_a_task_no_longer_than_one(
    state: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """O7: a laptop away from the network where its servers are."""
    silent = [socket.create_server(("127.0.0.1", 0)) for _ in range(4)]
    at = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
    urls = [f"http://127.0.0.1:{one.getsockname()[1]}" for one in silent]
    ids = ["local-url", *(f"local-url-{n}" for n in range(2, len(urls) + 1))]
    rows = [
        {
            "backend_id": own,
            "endpoint_url": f"{url}/v1/chat/completions",
            "model_name": _A,
            **_LOCAL_URL_DEFAULTS,
        }
        for own, url in zip(ids, urls, strict=True)
    ]
    kept = {
        f"local:{row['backend_id']}": {
            "provider": "local",
            "status": "failed",
            "tested_at": at,
            "backend_id": row["backend_id"],
            "model": _A,
            "endpoint": row["endpoint_url"],
            "reason": "off",
        }
        for row in rows
    }
    (state / "bifrost_overrides.yaml").write_text(yaml.safe_dump({"backends": rows}))
    (state / "model_tests.json").write_text(json.dumps(kept))
    monkeypatch.setattr(local_byok_route, "_RECHECK_TIMEOUT_S", 3)

    began = time.monotonic()
    asked = local_byok_route.recheck_failed_local_models(at_once=True)
    took = time.monotonic() - began

    assert [(one.base_url, one.back) for one in asked] == [(url, False) for url in urls]
    assert took < 2 * 3, "asked one after the other, four take twelve seconds"
    effect = _Effect()
    result = _dispatch(monkeypatch, tmp_path, effect)
    for one in silent:
        one.close()
    assert result["status"] == "failed"
    assert effect.calls == []


def test_ac211_with_two_models_the_one_that_is_off_is_passed_over(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O6."""
    _only(state, off_and_on.base, also_ready=True)
    effect = _Effect()

    result = _dispatch(monkeypatch, tmp_path, effect)

    assert effect.calls == [_B], result
    assert off_and_on.asked == []


def test_ac211_a_key_answers_while_the_only_own_server_is_off(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O6."""
    _only(state, off_and_on.base)
    _key()
    effect = _Effect()

    result = _dispatch(monkeypatch, tmp_path, effect)

    assert effect.calls == [_KEY_MODEL], result
    assert off_and_on.asked == []


def test_ac211_a_follow_up_asks_the_own_model_again_at_once_beside_a_key(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O9: the test before this one is the same without the answers."""
    _only(state, off_and_on.base)
    _key()
    off_and_on.models = [_A]
    before = _answers_of(off_and_on.base)
    monkeypatch.setattr(task_context, "given", lambda: before)
    effect = _Effect()

    result = _dispatch(monkeypatch, tmp_path, effect)

    assert effect.calls == [_A], result


def test_ac211_with_own_models_only_the_own_one_is_asked_again_at_once_beside_a_key(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O10."""
    _only(state, off_and_on.base)
    _key()
    write_model_scope("local")
    off_and_on.models = [_A]
    effect = _Effect()

    result = _dispatch(monkeypatch, tmp_path, effect)

    assert effect.calls == [_A], result


def test_ac211_ominodes_own_computers_keep_the_five_minutes(
    state: Path,
    off_and_on: _Server,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """O8."""
    _only(state, off_and_on.base)
    monkeypatch.setattr(
        port_mod,
        "resolve_or_mint_local_deployment_tenant_id",
        lambda _tenant: HOUSE_TENANT_SLUG,
    )

    _dispatch(monkeypatch, tmp_path, _Effect())

    assert off_and_on.asked == []
