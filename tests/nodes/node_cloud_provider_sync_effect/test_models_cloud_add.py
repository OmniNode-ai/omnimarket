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
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import click
import pytest
from pydantic import SecretStr

from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
    handler_cloud_provider_sync,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers.handler_cloud_provider_sync import (
    HandlerCloudKeyAnswers,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.models.model_cloud_key_offer import (
    ModelCloudKeyAnswer,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    PLANTED,
    Computer,
    computer,
    onex,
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


@pytest.mark.parametrize("typed", ["\n", "n\n", "no\n", ""])
def test_anything_but_a_yes_sends_nothing(computer: Computer, typed: str) -> None:
    """A2, AC3. The one request is the read of the account's list, from before the question:
    the question must say if a key is replaced. From the answer on, nothing leaves."""
    result = computer.models("cloud", "add", "openai", typed=typed)

    assert "Nothing was sent." in result.output
    assert set(computer.sent().values()) == {0}
    assert computer.heard() == {"dev": 1, "staging": 0, "prod": 0}
    (read,) = computer.dev.heard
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
    assert "may or may not be saved" in result.output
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


def test_a_key_whose_last_test_failed_stays_here(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A9."""
    from omnimarket.inference import local_byok_credential_adapter

    monkeypatch.setattr(
        local_byok_credential_adapter, "local_byok_key_test_failed", lambda _p: True
    )

    result = computer.models("cloud", "add", "openai", "--yes")

    assert result.exit_code == 1
    assert "onex models test openai" in result.output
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
        team: str = "team-a",
        provider: str = "openai",
        key: str = PLANTED,
    ) -> bool:
        container = computer.onex.container()
        return (
            container.get_service(HandlerCloudKeyAnswers)
            .handle(
                ModelCloudKeyAnswer(
                    environment=environment,
                    team=team,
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
    assert not answered(team="team-b")
    assert not answered(environment="staging")
    assert not answered(provider="gemini")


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
