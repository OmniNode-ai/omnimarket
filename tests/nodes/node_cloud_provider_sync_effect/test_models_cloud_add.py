# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models cloud add PROVIDER``: a saved key goes to the cloud in use after a yes
(OMN-28737 AC2 to AC5, AC8).

Failure modes, listed before the code:

A1  the key goes to an environment that is not in use, or more than once
A2  Enter, no, Ctrl-C, a closed input or a script without the flag sends the key
A3  a piped "y" counts as a person's yes
A4  the key is in the output, an error, a log line or a file of this command
A5  the question leaves out the environment, the account, that everyone uses the key, that cloud
    tasks use the provider saved last, or the key that it replaces
A6  the list cannot be read and the question guesses that nothing is replaced
A7  the answer is lost: the command says saved or not saved without looking, or sends again
A8  the account's key changes while the question is open, and is replaced without a word
A9  a key whose last test failed, no key, or a server's address goes to the cloud
A10 ``--yes`` sends more than the one provider that was named
A11 a "no" is not kept, so the question that comes by itself returns for the same key; or it is
    kept too widely: for a replaced key, another environment or another account
A12 the answer cannot be written down, and a saved key is told as not saved, or a "no" crashes
A13 the question names the account that was typed at the cloud login, and the key goes to another
A14 the cloud key is replaced by one of another account while the question is open
A15 the cloud does not say whose cloud key it is, and onex asks or sends all the same
A16 Ctrl-C after the key left reads as "not sent"
A17 an answer with a problem is told as no answer, or as a sure no
A18 after an end that nobody knows, the next question says nothing about it
A19 a key that was never tested, or whose recorded test was of an earlier key, goes to the cloud;
    also when only its value was replaced, under the same reference: while the test of the old
    key was running, or after a test whose time does not lie before the change, because the
    clock was set back or both fall in one second
A20 with ``--yes`` onex tells the person to look first, and sends at once
A21 the person waits as long for the question as for a save; or the save itself, or a script's
    ``--yes``, gets only the few seconds of the question
A22 without a key here, the command that onex names asks about another environment than the one
    in use
A23 two windows of onex keep an answer at the same moment and one answer is lost
A24 a window that never lets the answers go stops every other command
A25 onex does not say before it sends that no other computer can fetch the key, or says it after
"""

from __future__ import annotations

import contextlib
import fcntl
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import click
import httpx
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.cli.cli_secret import secret_group
from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_ref,
)
from omnimarket.models.cloud_provider_sync.model_cloud_key_offer import (
    ModelCloudKeyAnswer,
)
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudProviderSyncSettings,
)
from omnimarket.models.model_local_byok_credential import LOCAL_CREDENTIAL_TABLE
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
    handler_cloud_provider_sync,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudKeyAnswers,
    HandlerCloudModelOrder,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_model_order import (
    ModelCloudModelOrder,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    PLANTED,
    Computer,
    computer,
    onex,
)
from tests.nodes.node_cloud_provider_sync_effect.stand_in_cloud import (
    TEAM_A,
    TEAM_B,
)

pytestmark = pytest.mark.unit

__all__ = ["computer", "onex", "pytestmark"]


@pytest.fixture(autouse=True)
def set_up(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(handler_cloud_provider_sync.time, "sleep", lambda _s: None)
    caplog.set_level(logging.DEBUG)
    computer.keep_key("openai", "z-first", "a-second")
    computer.terminal()


def _no_trace(
    computer: Computer, output: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A4: the key is in no output, log line or file, but for the local key store."""
    assert PLANTED not in output
    assert PLANTED not in caplog.text
    for path in computer.onex.home.rglob("*"):
        if path.is_file() and not path.name.startswith("delegation.sqlite"):
            assert PLANTED.encode() not in path.read_bytes(), path


@pytest.mark.parametrize("environment", ["dev", "staging", "prod"])
def test_a_yes_sends_the_key_once_to_the_environment_in_use(
    computer: Computer, environment: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A1, A4."""
    computer.use(environment)
    computer.onex.keep_cloud_key(environment)

    result = computer.models("cloud", "add", "openai", typed="y\n")

    assert result.exit_code == 0, result.output
    assert computer.sent() == {n: int(n == environment) for n in computer.clouds}
    cloud = computer.clouds[environment]
    (sent,) = cloud.heard_of("POST")
    assert sent.body.count(PLANTED) == 1
    assert PLANTED not in sent.path + sent.headers
    (stored,) = cloud.active("openai")
    assert stored["models"] == ["z-first", "a-second"]
    assert "works in" in result.output
    _no_trace(computer, result.output, caplog)


@pytest.mark.parametrize("asked", [True, False], ids=["asked", "flag"])
def test_only_the_question_has_the_short_limit(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, asked: bool
) -> None:
    """A21: how long each request may take, in the order they leave."""
    limits: list[tuple[str, float]] = []
    send = httpx.Client.send

    def seen(client: httpx.Client, request: httpx.Request, **more: Any) -> Any:
        limits.append((request.method, request.extensions["timeout"]["read"]))
        return send(client, request, **more)

    monkeypatch.setattr(httpx.Client, "send", seen)

    computer.models(
        "cloud", "add", "openai", *([] if asked else ["--yes"]), typed="y\n"
    )

    before, save = limits[:2], limits[2:]
    assert before == [("GET", 5 if asked else 60)] * 2  # the list and the account
    assert save == [("GET", 60), ("GET", 60), ("POST", 60)]


@pytest.mark.parametrize("typed", ["\n", "n\n", "no\n", ""])
def test_anything_but_a_yes_sends_nothing(computer: Computer, typed: str) -> None:
    """A2, AC3. The two requests are from before the question: the account's list and its
    name, which the question must say. From the answer on, nothing leaves."""
    result = computer.models("cloud", "add", "openai", typed=typed)

    assert "Nothing was sent." in result.output
    assert set(computer.sent().values()) == {0}
    assert computer.heard() == {"dev": 2, "staging": 0, "prod": 0}
    for read in computer.dev.heard:
        assert read.method == "GET"
        assert PLANTED not in read.path + read.headers + read.body


def test_ctrl_c_sends_nothing(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A2."""

    def cut(*_a: object, **_k: object) -> bool:
        raise click.Abort

    monkeypatch.setattr(click, "confirm", cut)

    result = computer.models("cloud", "add", "openai")

    assert result.exit_code != 0
    assert set(computer.sent().values()) == {0}


def test_without_a_terminal_only_the_flag_is_a_yes(computer: Computer) -> None:
    """A2, A3."""
    computer.terminal(False)

    refused = computer.models("cloud", "add", "openai", typed="y\n")

    assert refused.exit_code == 1
    assert "Nothing was sent." in refused.output
    assert "--yes" in refused.output
    assert set(computer.heard().values()) == {0}

    sent = computer.models("cloud", "add", "openai", "--yes")

    assert sent.exit_code == 0, sent.output
    assert computer.sent()["dev"] == 1


def test_the_flag_needs_one_named_provider(computer: Computer) -> None:
    """A10."""
    computer.keep_key("gemini", "g")

    assert computer.models("cloud", "add", "--yes").exit_code == 2
    assert computer.models("cloud", "add", "openai", "gemini", "--yes").exit_code == 2
    assert set(computer.heard().values()) == {0}


@pytest.mark.parametrize("flag", [(), ("--yes",)])
def test_the_question_names_everything_a_yes_means(
    computer: Computer, flag: tuple[str, ...]
) -> None:
    """A5; with the flag the same facts are said."""
    first = computer.models("cloud", "add", "openai", *flag, typed="y\n").output
    computer.keep_key("openai", "m", key=PLANTED + "-new")
    second = computer.models("cloud", "add", "openai", *flag, typed="y\n").output

    for said in (first, second):
        assert "cloud dev" in said
        assert "Account: team-a. Everyone in this account will use it." in said
        assert "Cloud tasks use the provider that was saved last" in said
        assert said.count(NOT_FETCHED) == 1  # A25
    assert "It replaces" not in first
    assert "There is no OpenAI key in cloud dev yet." in first
    assert "It replaces the OpenAI key that is in cloud dev now." in second
    assert "There is no" not in second


@pytest.mark.parametrize("body", ["{}", "[]"])
@pytest.mark.parametrize("flag", [(), ("--yes",)])
def test_a_list_that_cannot_be_read_is_no_answer_about_a_replaced_key(
    computer: Computer, flag: tuple[str, ...], body: str
) -> None:
    """A6; an error whose body looks like an empty list is no empty list."""
    computer.dev.list_answer = (500, body)

    result = computer.models("cloud", "add", "openai", *flag, typed="y\n")

    assert result.exit_code == 1
    assert "does not know if this key would replace one" in result.output
    assert "There is no OpenAI key" not in result.output
    assert "Nothing was sent." in result.output
    assert set(computer.sent().values()) == {0}


def test_a_lost_answer_is_looked_up_and_the_key_is_not_sent_again(
    computer: Computer, caplog: pytest.LogCaptureFixture
) -> None:
    """A7: the cloud stored it."""
    computer.dev.drop_after_write = True

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 0, result.output
    assert "works in cloud dev" in result.output
    assert computer.sent()["dev"] == 1
    _no_trace(computer, result.output, caplog)


def test_a_lost_answer_that_the_list_does_not_settle_is_said_as_it_is(
    computer: Computer, caplog: pytest.LogCaptureFixture
) -> None:
    """A7: nobody knows."""
    computer.dev.drop_before_write = True

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    # The list may not have been read either, so nothing is said about it.
    assert (
        "Cloud dev did not answer. Your OpenAI key may or may not be saved there."
        in result.output
    )
    assert "onex --dev models cloud" in result.output
    assert "Nothing was sent" not in result.output
    assert computer.sent()["dev"] == 1
    _no_trace(computer, result.output, caplog)


def test_a_refusal_gives_the_clouds_reason_without_the_key(
    computer: Computer, caplog: pytest.LogCaptureFixture
) -> None:
    """A4."""
    computer.dev.refuse_write = (422, {"detail": f"OpenAI refused {PLANTED}"})

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "OpenAI refused [key]" in result.output
    assert "still works on this computer" in result.output
    _no_trace(computer, result.output, caplog)


def test_a_key_that_arrives_while_the_question_is_open_is_not_replaced(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A8."""

    def yes(*_a: object, **_k: object) -> bool:
        computer.dev.add("openai", ["of-a-colleague"])
        return True

    monkeypatch.setattr(click, "confirm", yes)

    result = computer.models("cloud", "add", "openai")

    assert result.exit_code == 1
    assert "changed while onex asked" in result.output
    assert computer.sent()["dev"] == 0


@pytest.mark.parametrize("provider", ["gemini", "local", "openai_compatible"])
def test_no_key_and_an_address_stop_before_any_request(
    computer: Computer, provider: str
) -> None:
    """A9."""
    if provider == "openai_compatible":
        computer.keep_key(provider, "m")

    result = computer.models("cloud", "add", provider, "--yes")

    assert result.exit_code == 1
    assert "Nothing was sent." in result.output
    assert set(computer.heard().values()) == {0}


def test_a_key_whose_last_test_failed_stays_here(computer: Computer) -> None:
    """A9."""
    computer.record_test("openai", "failed")

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "The last test of your OpenAI key failed." in result.output
    assert "onex models test openai" in result.output
    assert set(computer.heard().values()) == {0}


def test_without_a_key_here_the_named_command_is_for_this_environment(
    computer: Computer,
) -> None:
    """A9, A22: ``onex models add`` asks about the environment it runs in."""
    result = computer.models("cloud", "add", "deepseek", "--yes")

    assert result.exit_code == 1
    assert "There is no DeepSeek key on this computer." in result.output
    assert "Run: onex --dev models add deepseek. Nothing was sent." in result.output
    assert set(computer.heard().values()) == {0}


def _signed_out(computer: Computer) -> None:
    computer.sign_out()


def _key_of_staging(computer: Computer) -> None:
    computer.onex.keep_cloud_key("staging")


def _own_models(computer: Computer) -> None:
    write_model_scope("local")


@pytest.mark.parametrize("before", [_signed_out, _key_of_staging, _own_models])
def test_no_request_leaves_when_cloud_work_cannot_start(
    computer: Computer, before: Callable[[Computer], None]
) -> None:
    """A2, AC3."""
    before(computer)

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "Nothing was sent." in result.output
    assert set(computer.heard().values()) == {0}


def test_an_answer_is_kept_for_this_key_account_and_environment_only(
    computer: Computer,
) -> None:
    """A11."""

    def answered(
        environment: str = "dev",
        team: tuple[str, str] = TEAM_A,
        provider: str = "openai",
        key: str = PLANTED,
    ) -> bool:
        container = computer.onex.container()
        return (
            container.get_service(HandlerCloudKeyAnswers)
            .handle(
                ModelCloudKeyAnswer(
                    environment=environment,
                    team_id=UUID(team[0]),
                    provider=provider,
                    key=SecretStr(key),
                )
            )
            .answered
        )

    assert not answered()

    computer.models("cloud", "add", "openai", typed="n\n")

    assert answered()
    assert not answered(key=PLANTED + "-new")
    assert not answered(team=TEAM_B)
    assert not answered(environment="staging")
    assert not answered(provider="gemini")


def test_two_windows_that_answer_at_the_same_moment_keep_both_answers(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A23: each waits after its reading until the other has read as well, or a while."""
    read, both_read = handler_cloud_provider_sync._read, threading.Barrier(2)

    def slow_read(file: str) -> dict[str, object]:
        kept = read(file)
        with contextlib.suppress(threading.BrokenBarrierError):
            both_read.wait(timeout=1)
        return kept

    def answer(provider: str, *, keep: bool) -> bool:
        return (
            computer.onex.container()
            .get_service(HandlerCloudKeyAnswers)
            .handle(
                ModelCloudKeyAnswer(
                    environment="dev",
                    team_id=UUID(TEAM_A[0]),
                    provider=provider,
                    key=SecretStr(PLANTED),
                    keep=keep,
                )
            )
            .answered
        )

    monkeypatch.setattr(handler_cloud_provider_sync, "_read", slow_read)
    windows = [
        threading.Thread(target=answer, args=(provider,), kwargs={"keep": True})
        for provider in ("openai", "gemini")
    ]
    for window in windows:
        window.start()
    for window in windows:
        window.join()
    monkeypatch.setattr(handler_cloud_provider_sync, "_read", read)

    assert [answer(provider, keep=False) for provider in ("openai", "gemini")] == [
        True,
        True,
    ]


def test_a_window_that_holds_the_answers_stops_no_other_command(
    computer: Computer,
) -> None:
    """A24: the no counts, and onex may only ask again."""
    held = computer.onex.home / ".onex" / "cloud-key-answers.json.lock"
    with held.open("w", encoding="utf-8") as other_window:
        fcntl.flock(other_window, fcntl.LOCK_EX)
        began = time.monotonic()
        result = computer.models("cloud", "add", "openai", typed="n\n")

    assert result.exit_code == 0, result.output
    assert "Nothing was sent." in result.output
    assert time.monotonic() - began < 60
    assert computer.sent()["dev"] == 0
    assert not (computer.onex.home / ".onex" / "cloud-key-answers.json").exists()


def test_the_wait_for_another_window_is_read_before_anything_is_sent(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A26: keeping what was agreed cannot fail because onex is replaced meanwhile."""
    settings = computer.onex.settings.model_copy(update={"keep_wait_seconds": 0.05})
    computer.onex.settings = settings
    container = computer.onex.container()
    answers = container.get_service(HandlerCloudKeyAnswers)
    orders = container.get_service(HandlerCloudModelOrder)
    waits: list[float] = []

    def replaced(*_: object, **__: object) -> object:
        raise FileNotFoundError("contract.yaml")

    monkeypatch.setattr(
        handler_cloud_provider_sync,
        "wait_for_flock",
        lambda _handle, _path, seconds: waits.append(seconds),
    )
    monkeypatch.setattr(ModelCloudProviderSyncSettings, "model_validate", replaced)
    team = UUID(TEAM_A[0])
    answers.handle(
        ModelCloudKeyAnswer(
            environment="dev",
            team_id=team,
            provider="openai",
            key=SecretStr(PLANTED),
            keep=True,
        )
    )
    orders.agreed(
        ModelCloudModelOrder(
            provider="openai",
            environment="dev",
            team_id=team,
            here=("model-a",),
            cloud=("model-a",),
            in_cloud=True,
            api_key_ref="ref-0",
            version=1,
        ),
        ("model-a",),
    )

    assert waits == [0.05, 0.05]


def test_the_kept_answers_are_private_and_hold_no_key(
    computer: Computer, caplog: pytest.LogCaptureFixture
) -> None:
    """A4, A11."""
    result = computer.models("cloud", "add", "openai", typed="n\n")

    path: Path = computer.onex.home / ".onex" / "cloud-key-answers.json"
    assert path.stat().st_mode & 0o777 == 0o600
    _no_trace(computer, result.output, caplog)


def test_a_damaged_file_of_answers_asks_again(computer: Computer) -> None:
    """A11: it must not stop the command, nor count as an answer."""
    path: Path = computer.onex.home / ".onex" / "cloud-key-answers.json"
    path.write_text('{"dev": 3', encoding="utf-8")

    result = computer.models("cloud", "add", "openai", typed="y\n")

    assert result.exit_code == 0, result.output
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("typed", ["y\n", "n\n"])
def test_an_answer_that_cannot_be_kept_changes_nothing_else(
    computer: Computer, typed: str
) -> None:
    """A12."""
    (computer.onex.home / ".onex" / "cloud-key-answers.json").mkdir()

    result = computer.models("cloud", "add", "openai", typed=typed)

    assert result.exit_code == 0, result.output
    said = "works in cloud dev" if typed == "y\n" else "Nothing was sent."
    assert said in result.output
    assert computer.sent()["dev"] == int(typed == "y\n")


@pytest.mark.parametrize("flag", [(), ("--yes",)], ids=["asked", "yes"])
def test_that_no_other_computer_can_fetch_the_key_is_said_before_it_is_sent(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, flag: tuple[str, ...]
) -> None:
    """A25: whoever stops here has read it, and the cloud has heard of no key."""
    said: list[str] = []
    echo = click.echo

    def heard(message: Any = None, **named: Any) -> None:
        said.append(str(message))
        if NOT_FETCHED in str(message):
            assert computer.sent()["dev"] == 0
        echo(message, **named)

    monkeypatch.setattr(handler_cloud_provider_sync.click, "echo", heard)

    result = computer.models("cloud", "add", "openai", *flag, typed="y\n")

    assert computer.sent()["dev"] == 1, result.output
    assert sum(NOT_FETCHED in line for line in said) == 1
    if not flag:
        assert result.output.index(NOT_FETCHED) < result.output.index("Use this key")


def test_the_question_names_the_account_that_the_cloud_names(
    computer: Computer,
) -> None:
    """A13: ``cloud login --tenant-slug NAME`` keeps NAME without asking the cloud."""
    computer.onex.keep_cloud_key("dev", team="a-name-someone-typed")

    result = computer.models("cloud", "add", "openai", typed="y\n")

    assert result.exit_code == 0, result.output
    assert "Account: team-a. Everyone in this account will use it." in result.output
    assert "a-name-someone-typed" not in result.output


@pytest.mark.parametrize(
    ("account", "sent"), [(TEAM_B, 0), (TEAM_A, 1)], ids=["another", "the_same"]
)
def test_a_cloud_key_replaced_while_the_question_is_open(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    account: tuple[str, str],
    sent: int,
) -> None:
    """A14: the saved name stays the same. A new cloud key of the same account is fine."""
    computer.dev.other_keys["cloud-key-new"] = account

    def yes(*_a: object, **_k: object) -> bool:
        computer.onex.keep_cloud_key("dev", key="cloud-key-new")
        return True

    monkeypatch.setattr(click, "confirm", yes)

    result = computer.models("cloud", "add", "openai")

    assert computer.sent()["dev"] == sent
    assert result.exit_code == 1 - sent, result.output
    assert "cloud-key-new" in computer.dev.heard[-1].headers
    if not sent:
        assert "changed while onex asked" in result.output
        assert "Nothing was sent." in result.output


_NO_NAME: dict[str, dict[str, Any]] = {
    "no_route": {"whoami_answer": (404, '{"detail": "Not Found"}')},
    "not_allowed": {"whoami_answer": (403, '{"message": "Forbidden"}')},
    "problem": {"whoami_answer": (500, "{}")},
    "moved": {"whoami_answer": (302, "")},
    "not_json": {"whoami_answer": (200, "<html>sign in</html>")},
    "no_account": {"whoami_answer": (200, "{}")},
    "no_id": {"whoami_answer": (200, '{"tenant_id": "x", "tenant_slug": "team-a"}')},
    "silent": {"whoami_silent": True},
}


@pytest.mark.parametrize("flag", [(), ("--yes",)])
@pytest.mark.parametrize("answer", _NO_NAME)
def test_without_the_accounts_name_there_is_no_question(
    computer: Computer, answer: str, flag: tuple[str, ...]
) -> None:
    """A15."""
    for name, value in _NO_NAME[answer].items():
        setattr(computer.dev, name, value)

    result = computer.models("cloud", "add", "openai", *flag, typed="y\n")

    assert result.exit_code == 1
    assert "Use this key" not in result.output
    assert "Account:" not in result.output
    assert "whose account your cloud key is for" in result.output
    assert "could not read the keys" not in result.output
    assert "Nothing was sent." in result.output
    assert computer.sent()["dev"] == 0


@pytest.mark.parametrize("answer", _NO_NAME)
def test_the_account_is_asked_for_again_right_before_the_save(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """A14, A15: the cloud named it for the question, and then no more."""

    def yes(*_a: object, **_k: object) -> bool:
        for name, value in _NO_NAME[answer].items():
            setattr(computer.dev, name, value)
        return True

    monkeypatch.setattr(click, "confirm", yes)

    result = computer.models("cloud", "add", "openai")

    assert result.exit_code == 1
    assert "Nothing was sent." in result.output
    assert computer.sent()["dev"] == 0


def _cut(_seconds: float) -> None:
    raise KeyboardInterrupt


def test_ctrl_c_after_the_key_left_says_that_it_may_be_saved(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A16: the cloud has the key, its answer was lost, and Ctrl-C comes during the look."""
    computer.dev.drop_after_write = True
    monkeypatch.setattr(handler_cloud_provider_sync.time, "sleep", _cut)

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "Your OpenAI key may be saved there." in result.output
    assert "onex --dev models cloud" in result.output
    assert "Aborted!" not in result.output
    assert "Nothing was sent" not in result.output
    assert len(computer.dev.active("openai")) == computer.sent()["dev"] == 1


@pytest.mark.parametrize("status", [500, 503, 302, 408, 200, 201])
def test_an_answer_with_a_problem_is_no_silence_and_no_sure_no(
    computer: Computer, status: int
) -> None:
    """A17: 200 and 201 name no key."""
    computer.dev.refuse_write = (status, {})

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "did not answer" not in result.output
    assert "did not take" not in result.output
    assert "Cloud dev had a problem" in result.output
    assert "may or may not be saved" in result.output
    assert "onex --dev models cloud" in result.output
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("status", [408, 500, 503])
def test_a_key_that_was_stored_before_the_problem_is_found(
    computer: Computer, status: int
) -> None:
    """A17."""
    computer.dev.answer_after_write = (status, {})

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 0, result.output
    assert "works in cloud dev" in result.output
    assert computer.sent()["dev"] == 1


#: The owner chose these words on 31 December 2026.
NOT_FETCHED = (
    "Your other computers cannot fetch this key from the cloud. To use it there too, save it "
    "on the Provider API Keys page of the web app."
)
_EARLIER = "An earlier try to save this key there ended without a clear answer."


@pytest.mark.parametrize("end", ["lost", "ctrl_c"])
def test_after_an_unknown_end_the_next_try_first_says_to_look(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, end: str
) -> None:
    """A18: until a save of this key is known to have worked."""
    first = computer.models("cloud", "add", "openai", typed="n\n")
    computer.dev.drop_before_write = True
    with monkeypatch.context() as patch:
        if end == "ctrl_c":
            patch.setattr(handler_cloud_provider_sync.time, "sleep", _cut)
        computer.models("cloud", "add", "openai", "--yes")
    computer.dev.drop_before_write = False
    declined = computer.models("cloud", "add", "openai", typed="n\n")
    again = computer.models("cloud", "add", "openai", typed="y\n")
    after = computer.models("cloud", "add", "openai", typed="n\n")

    assert _EARLIER not in first.output
    for said in (declined.output, again.output):
        assert _EARLIER in said
        assert said.index("onex --dev models cloud") < said.index("Use this key")
    assert "works in cloud dev" in again.output
    assert _EARLIER not in after.output


def test_a_refusal_is_a_known_end(computer: Computer) -> None:
    """A18: a later refusal does not settle an earlier unknown end either."""
    computer.dev.refuse_write = (422, {"detail": "no"})
    computer.models("cloud", "add", "openai", "--yes")
    assert _EARLIER not in computer.models("cloud", "add", "openai", typed="n\n").output

    computer.dev.refuse_write = (503, {})
    computer.models("cloud", "add", "openai", "--yes")
    computer.dev.refuse_write = (422, {"detail": "no"})
    computer.models("cloud", "add", "openai", "--yes")

    assert _EARLIER in computer.models("cloud", "add", "openai", typed="n\n").output


def _never(computer: Computer) -> None:
    computer.keep_key("gemini", "g", test=None)


def _of_an_earlier_key(computer: Computer) -> None:
    computer.keep_key("gemini", "g", test=None)
    computer.record_test("gemini", "passed", datetime.now(UTC) - timedelta(hours=1))


def _set_again(
    computer: Computer, value: str, tested: timedelta = -timedelta(minutes=30)
) -> None:
    """Gemini's key, saved an hour ago and tested since, is set again by its reference."""
    computer.keep_key("gemini", "g", key=PLANTED)
    with sqlite3.connect(LocalByokCredentialStore().db_path) as store:
        store.execute(
            f"UPDATE {LOCAL_CREDENTIAL_TABLE} SET registered_at = datetime('now', '-1 hour')"
        )
    computer.record_test("gemini", "passed", datetime.now(UTC) + tested)
    ref = resolve_local_byok_credential_ref("gemini")
    assert ref is not None
    done = CliRunner().invoke(secret_group, ["set", ref, "--force"], input=value)
    assert done.exit_code == 0, done.output


def _replaced_in_place(computer: Computer) -> None:
    _set_again(computer, "another-made-up-key")


def _replaced_after_the_clock_was_set_back(computer: Computer) -> None:
    _set_again(computer, "another-made-up-key", timedelta(hours=1))


def _replaced_while_the_old_key_was_tested(computer: Computer) -> None:
    """A test is recorded when it ends, with the time at which it began."""
    began = datetime.now(UTC) - timedelta(seconds=20)
    _set_again(computer, "another-made-up-key")
    computer.record_test("gemini", "passed", began)


def _throttled(computer: Computer) -> None:
    computer.keep_key("gemini", "g", test="throttled")


@pytest.mark.parametrize(
    "before",
    [
        _never,
        _of_an_earlier_key,
        _replaced_in_place,
        _replaced_after_the_clock_was_set_back,
        _replaced_while_the_old_key_was_tested,
        _throttled,
    ],
)
@pytest.mark.parametrize("flag", [(), ("--yes",)])
def test_a_key_without_a_passed_test_is_not_offered(
    computer: Computer, before: Callable[[Computer], None], flag: tuple[str, ...]
) -> None:
    """A19, AC2."""
    before(computer)

    result = computer.models("cloud", "add", "gemini", *flag, typed="y\n")

    assert result.exit_code == 1
    # Also true of a test that the provider put off: there was one, and it did not pass.
    assert "Your Google Gemini key has not passed a test yet." in result.output
    assert "onex models test gemini" in result.output
    assert "Nothing was sent." in result.output
    assert "Use this key" not in result.output
    assert set(computer.heard().values()) == {0}


def test_the_same_key_set_again_keeps_its_passed_test(computer: Computer) -> None:
    """A19: the test was of this very key."""
    _set_again(computer, PLANTED)

    result = computer.models("cloud", "add", "gemini", "--yes")

    assert result.exit_code == 0, result.output
    assert computer.sent()["dev"] == 1


def test_with_the_flag_a_second_try_does_not_say_look_first(computer: Computer) -> None:
    """A20: nobody can look before a key that is sent at once."""
    computer.dev.drop_before_write = True
    computer.models("cloud", "add", "openai", "--yes")
    computer.dev.drop_before_write = False

    again = computer.models("cloud", "add", "openai", "--yes")

    assert _EARLIER in again.output
    assert "You can look with: onex --dev models cloud" in again.output
    assert "Look first" not in again.output
    assert "works in cloud dev" in again.output
