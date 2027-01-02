# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models add`` asks once whether the key that passed its test is for the cloud too
(OMN-28737 AC2, AC3).

Failure modes, listed before the code:

M1  the question does not come after a passed test, or comes after a failed one
M2  a script, piped text or ``--json`` is asked, or sends the key without the flag
M3  the question returns for a key that was answered about, or does not come for a new key
M4  the add of someone who is signed out, or keeps to own models, ends in an error or a warning
M5  ``--cloud`` is a yes for this key, but a cloud that refuses it ends without an error code
M6  ``--json`` with ``--cloud`` prints sentences between its JSON lines
M7  a provider that is an address is asked about
M8  after a "no", or a new key that nobody was asked about, the cloud's models change all the same
M10 the cloud cannot be asked, and the add that worked ends with an error code, or hides why
M11 a new key, for which nobody was asked, takes the cloud's models along although both sides had
    the same ones; M8 cannot see it, as a "no" or other models stop the change there too
M12 the same after a "no" to the key that both sides had
M9  other models for the same key, as the TUI saves them, do not reach the cloud, or the key goes too
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from omnimarket.handlers import model_key_add
from omnimarket.handlers.model_key_words import key_was_kept
from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    PLANTED,
    Computer,
    computer,
    onex,
)

pytestmark = pytest.mark.unit

__all__ = ["computer", "onex", "pytestmark"]

ASK = "Use this key in cloud dev too?"


@pytest.fixture(autouse=True)
def tested(computer: Computer, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """The key is stored as it is; its test, which would call the provider, ends as told."""
    end = {"status": "passed"}

    def store(
        provider: str, key: str, models: tuple[str, ...], *_: Any
    ) -> ModelModelTestResult:
        if key_was_kept(end["status"]):
            computer.keep_key(provider, *models, key=key, test=end["status"])
        return ModelModelTestResult(
            provider=provider,
            status=end["status"],
            tested_at="2026-12-30T12:00:00+00:00",
            model=models[0],
            reason=None if end["status"] == "passed" else "no",
        )

    monkeypatch.setattr(model_key_add, "store_and_test_key", store)
    monkeypatch.setattr("omnimarket.cli.cli_secret._read_model_key", lambda _n: PLANTED)
    computer.terminal()
    return end


def _add(computer: Computer, *flags: str, typed: str = "", key: str = "openai") -> Any:
    return computer.models("add", key, "--model", "m", *flags, typed=typed)


def test_a_passed_test_is_followed_by_one_question(computer: Computer) -> None:
    """M1."""
    result = _add(computer, typed="y\n")

    assert result.exit_code == 0, result.output
    assert result.output.count(ASK) == 1
    assert computer.sent() == {"dev": 1, "staging": 0, "prod": 0}
    assert PLANTED not in result.output


def test_a_failed_test_is_not(computer: Computer, tested: dict[str, str]) -> None:
    """M1."""
    tested["status"] = "failed"

    result = _add(computer, typed="y\n")

    assert ASK not in result.output
    assert set(computer.heard().values()) == {0}


@pytest.mark.parametrize("why", ["no_terminal", "json"])
def test_a_script_is_not_asked_and_sends_nothing(computer: Computer, why: str) -> None:
    """M2."""
    if why == "no_terminal":
        computer.terminal(False)

    result = _add(computer, *(["--json"] if why == "json" else []), typed="y\n")

    assert result.exit_code == 0, result.output
    assert ASK not in result.output
    assert set(computer.heard().values()) == {0}


def test_a_key_is_asked_about_once_and_a_new_key_again(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M3."""
    first = _add(computer, typed="n\n")
    assert ASK in first.output
    again = _add(computer, typed="y\n")
    assert ASK not in again.output

    monkeypatch.setattr(
        "omnimarket.cli.cli_secret._read_model_key", lambda _n: PLANTED + "-new"
    )

    new_key = _add(computer, typed="n\n")
    assert ASK in new_key.output
    assert set(computer.sent().values()) == {0}


@pytest.mark.parametrize("why", ["signed_out", "own_models"])
def test_without_a_cloud_the_add_ends_as_before(computer: Computer, why: str) -> None:
    """M4."""
    if why == "signed_out":
        computer.sign_out()
    else:
        write_model_scope("local")

    result = _add(computer)

    assert result.exit_code == 0, result.output
    assert "cloud" not in result.output.lower()
    assert set(computer.heard().values()) == {0}


def test_the_flag_is_a_yes_for_this_key_without_a_terminal(computer: Computer) -> None:
    """M2, M5, M6."""
    computer.terminal(False)

    result = _add(computer, "--cloud", "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "passed"
    assert computer.sent()["dev"] == 1


@pytest.mark.parametrize("why", ["refused", "signed_out"])
def test_the_flag_ends_with_an_error_when_the_cloud_has_no_key(
    computer: Computer, why: str
) -> None:
    """M5: the key was saved here, and the script must learn that it is not there."""
    computer.terminal(False)
    if why == "refused":
        computer.dev.refuse_write = (422, {"detail": "no such plan"})
    else:
        computer.sign_out()

    result = _add(computer, "--cloud")

    assert result.exit_code == 1
    assert ("no such plan" if why == "refused" else "not signed in") in result.output


def test_the_flag_says_that_a_key_with_a_put_off_test_was_not_sent(
    computer: Computer, tested: dict[str, str]
) -> None:
    """M5: the key is saved here, its test said nothing, and it is not in the cloud."""
    tested["status"] = "throttled"

    result = _add(computer, "--cloud")

    assert result.exit_code == 1
    assert (
        "Your OpenAI key was not sent to cloud dev, because it has not passed a test yet. "
        "Run: onex models test openai, then: onex --dev models cloud add openai"
        in result.output
    )
    assert set(computer.sent().values()) == {0}

    without = _add(computer)  # nobody asked for the cloud

    assert "was not sent to" not in without.output


def test_an_address_is_not_asked_about(computer: Computer) -> None:
    """M7."""
    result = _add(
        computer, "--url", "http://127.0.0.1:9", typed="y\n", key="openai_compatible"
    )

    assert "cloud" not in result.output.lower()
    assert set(computer.heard().values()) == {0}


def _in_both(computer: Computer) -> None:
    computer.keep_key("openai", "a", "b")
    computer.dev.add("openai", ["a", "b"])


def test_a_no_to_a_new_key_leaves_the_models_in_the_cloud_alone(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M8: at a terminal with a no, and as the TUI runs it, where no one was asked yet."""
    _in_both(computer)
    for key, flags in (("-new", ()), ("-newer", ("--json",))):
        monkeypatch.setattr(
            "omnimarket.cli.cli_secret._read_model_key",
            lambda _n, key=key: PLANTED + key,
        )
        result = _add(computer, *flags, typed="n\n")
        assert result.exit_code == 0, result.output

    same = _add(computer, "--model", "z", typed="n\n")  # the key of before, and a no

    assert ASK in same.output
    assert computer.dev.active("openai")[0]["models"] == ["a", "b"]
    assert set(computer.sent().values()) == {0}


def test_a_new_key_that_nobody_was_asked_about_changes_no_models_in_the_cloud(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """M11: as the TUI runs it; only the other key stops the change."""
    _in_both(computer)
    monkeypatch.setattr(
        "omnimarket.cli.cli_secret._read_model_key", lambda _n: PLANTED + "-new"
    )

    result = _add(computer, "--json")

    assert result.exit_code == 0, result.output
    assert ASK not in result.output
    assert computer.dev.active("openai")[0]["models"] == ["a", "b"]
    assert set(computer.sent().values()) == {0}


def test_a_no_changes_no_models_in_the_cloud(computer: Computer) -> None:
    """M12: the same key, so only the "no" stops the change."""
    _in_both(computer)

    result = _add(computer, typed="n\n")

    assert result.exit_code == 0, result.output
    assert ASK in result.output
    assert computer.dev.active("openai")[0]["models"] == ["a", "b"]
    assert set(computer.sent().values()) == {0}


def test_other_models_for_the_same_key_go_without_the_key(computer: Computer) -> None:
    """M9."""
    _in_both(computer)

    result = _add(computer, "--json")

    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "passed"
    assert computer.dev.active("openai")[0]["models"] == ["m"]
    (write,) = computer.dev.heard_of("PATCH")
    assert PLANTED not in write.body
    assert computer.dev.heard_of("POST") == []


@pytest.mark.parametrize("why", ["no_list", "no_account"])
def test_an_add_that_worked_is_no_error_when_the_cloud_cannot_be_asked(
    computer: Computer, why: str
) -> None:
    """M10."""
    if why == "no_list":
        computer.dev.list_answer = (500, "{}")
    else:
        computer.dev.whoami_answer = (404, "{}")

    result = _add(computer, typed="y\n")

    assert result.exit_code == 0, result.output
    assert ASK not in result.output
    said = (
        "had a problem" if why == "no_list" else "whose account your cloud key is for"
    )
    assert said in result.output
    assert "Nothing was sent." in result.output
    assert set(computer.sent().values()) == {0}
