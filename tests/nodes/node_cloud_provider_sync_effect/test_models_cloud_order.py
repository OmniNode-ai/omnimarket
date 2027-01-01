# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A provider's models and their order, here and in the cloud (OMN-28737 AC6, AC7).

Failure modes, listed before the code:

R1  a changed order is not sent, or without the version it was read at
R2  it goes to another environment, or a change made on dev is sent by itself later on prod
R3  both sides changed and one wins silently: a write leaves, or the list here changes, before
    the answer
R4  a stale version is taken for success, or sent again by itself
R5  "cloud" as the answer does not give the cloud's models and order here, or writes to the
    cloud; "neither" or an empty answer changes anything
R6  the change here fails, or ends with an error code, because the cloud has a problem
R7  signed out, only own models, a provider that is not in the cloud, or a server of
    8 December: a write leaves, or the change here says something about a cloud
R8  removing the key here removes it in the cloud, or nobody says that it is still there
R9  a difference is not shown in the lists
R11 a key store that cannot be read stops a command before its own work
R12 a model that the provider does not list for the key here is taken over, is left out without
    a word, or keeps the others out
R13 the provider's list cannot be read, and models are taken over unchecked
R10 without a terminal the command waits for an answer or picks a side
R14 ``models first``, which the TUI runs for "try first", changes the order here and the cloud never
    hears of it; or it wins over a change made there; or ``--clear``, which names no provider, breaks
    or asks the cloud
R15 a cloud that lists no models counts as "changed on this computer", and gets the ones here unasked
R16 onex names a command that stops for the same reason: the cloud does not say whose account it is,
    cannot change models yet, or does not have the key; or the key was just removed here
R17 a command that onex names goes to another environment than the one in use, or it runs into
    the sentence before it
R18 a cloud key that may not read the list, 403, is told as a problem that passes: trying again
    never helps
R19 taking over the cloud's list stops half way: a list stays that nobody chose, or onex says that
    nothing was changed when something was
R20 someone else sent the same list a moment earlier, and onex sends the person to a command for
    nothing
R21 the cloud's order is taken over, and a model chosen before with ``models first`` is still tried
    first here; or the choice of another provider's model is lost by it; or a choice that no longer
    counted, because its model had left the list, counts again and changes the provider tried first
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import httpx
import pytest

from omnimarket.handlers import handler_model_keys
from omnimarket.handlers.delegation_first_choice import (
    read_first_choice,
    selected_model_routes,
)
from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    resolve_local_byok_credential_models,
)
from omnimarket.nodes.node_cloud_provider_sync_effect.handlers import (
    handler_cloud_provider_sync,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup import (
    ModelSetupRefusedError,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    Computer,
    computer,
    onex,
)

pytestmark = pytest.mark.unit

__all__ = ["computer", "onex", "pytestmark"]

NOTHING = {"dev": 0, "staging": 0, "prod": 0}


@pytest.fixture(autouse=True)
def both(computer: Computer) -> None:
    """OpenAI is here and in cloud dev with the same models."""
    computer.terminal()
    computer.keep_key("openai", "a", "b")
    computer.keep_key("gemini", "g")
    computer.dev.add("openai", ["a", "b"])


@pytest.fixture(autouse=True)
def lists(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str] | None]:
    """What OpenAI lists for the key here; None: it does not answer."""
    names: dict[str, list[str] | None] = {"openai": ["a", "b", "c"]}

    def listed(**_: object) -> dict[str, object]:
        if names["openai"] is None:
            raise httpx.ConnectError("no answer")
        return {"data": [{"id": name} for name in names["openai"]]}

    monkeypatch.setattr(byok_model_discovery, "get_models_json", listed)
    return names


def _here(provider: str = "openai") -> list[str]:
    return list(resolve_local_byok_credential_models(provider))


def _cloud(computer: Computer) -> list[str]:
    models: list[str] = computer.dev.active("openai")[0]["models"]
    return models


def _changed_there(computer: Computer, *models: str) -> None:
    """Someone in the account changes the models on the web page."""
    row = computer.dev.active("openai")[0]
    row["models"], row["version"] = list(models), row["version"] + 1


def test_a_new_order_goes_to_the_environment_in_use_with_its_version(
    computer: Computer,
) -> None:
    """R1, R2."""
    _changed_there(computer, "a", "b")  # version 2, the same models

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert "Cloud dev now uses the same models and order." in result.output
    assert _here() == _cloud(computer) == ["b", "a"]
    assert computer.sent() == {**NOTHING, "dev": 1}
    (write,) = computer.dev.heard_of("PATCH")
    assert json.loads(write.body) == {"models": ["b", "a"], "expected_version": 2}


def test_after_a_switch_nothing_is_sent_by_itself(computer: Computer) -> None:
    """R2: changed on dev, then onex is opened on prod."""
    computer.models("reorder", "openai", "b", "a")
    before = computer.sent()
    computer.clouds["prod"].add("openai", ["a", "b"])
    computer.use("prod")

    for command in (("list",), ("cloud",), ("reorder", "gemini", "g")):
        computer.models(*command)

    assert computer.sent() == before


@pytest.mark.parametrize("answer", ["here", "cloud", "neither", ""])
def test_both_changed_shows_both_and_asks(computer: Computer, answer: str) -> None:
    """R3, R5."""
    computer.models("cloud", "order", "openai")  # both sides have a, b
    _changed_there(computer, "b", "a", "c")

    changed = computer.models("reorder", "openai", "b", "a")

    assert changed.exit_code == 0, changed.output
    assert "on this computer: b, a" in changed.output
    assert "in cloud dev: b, a, c" in changed.output
    assert (
        "Nothing was sent. Run: onex --dev models cloud order openai" in changed.output
    )
    assert computer.sent() == NOTHING
    assert (_here(), _cloud(computer)) == (["b", "a"], ["b", "a", "c"])

    asked = computer.models("cloud", "order", "openai", typed=f"{answer}\n")

    assert asked.exit_code == 0, asked.output
    assert "They are different on the two sides." in asked.output
    if answer == "here":
        assert _here() == _cloud(computer) == ["b", "a"]
    elif answer == "cloud":
        assert _here() == _cloud(computer) == ["b", "a", "c"]
        assert computer.sent() == NOTHING
    else:
        assert "Nothing was changed." in asked.output
        assert (_here(), _cloud(computer)) == (["b", "a"], ["b", "a", "c"])
        assert computer.sent() == NOTHING


@pytest.mark.parametrize(
    ("chosen", "then"),
    [
        (("openai", "b"), ("openai", "c")),
        (("gemini", "g"), ("gemini", "g")),
        (None, None),
    ],
    ids=["of_this_provider", "of_another", "none"],
)
def test_the_first_model_of_the_cloud_is_tried_first_here(
    computer: Computer, chosen: tuple[str, str] | None, then: tuple[str, str] | None
) -> None:
    """R21."""
    if chosen is not None:
        assert computer.models("first", *chosen).exit_code == 0
    assert read_first_choice() == chosen
    _changed_there(computer, "c", "b", "a")

    taken = computer.models("cloud", "order", "openai", "--use", "cloud")

    assert taken.exit_code == 0, taken.output
    assert "first tried first: c, b, a" in taken.output
    assert _here() == ["c", "b", "a"]
    assert read_first_choice() == then


@pytest.mark.parametrize("there", [("i", "h"), ("g", "h")], ids=["gone", "back"])
def test_a_choice_that_no_longer_counted_stays_without_effect(
    computer: Computer, lists: dict[str, list[str] | None], there: tuple[str, ...]
) -> None:
    """R21: the chosen model was removed here. The cloud's list may still hold it."""

    def tried_first() -> tuple[str | None, str]:
        route = selected_model_routes("code_generation")[0]
        return route.backend_id, route.model_id

    lists["openai"] = ["a", "b", "g", "h", "i"]
    computer.keep_key("gemini", "g", "h")
    computer.dev.add("gemini", ["h"])
    usual = tried_first()
    assert computer.models("first", "gemini", "g").exit_code == 0
    assert tried_first() != usual
    assert computer.models("remove", "gemini", "--model", "g").exit_code == 0
    assert tried_first() == usual
    row = computer.dev.active("gemini")[0]
    row["models"], row["version"] = list(there), row["version"] + 1

    taken = computer.models("cloud", "order", "gemini", "--use", "cloud")

    assert taken.exit_code == 0, taken.output
    assert _here("gemini") == list(there)
    assert tried_first() == usual


def test_a_choice_that_cannot_be_written_leaves_the_list_for_a_second_run(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R19: the disk is full. Nothing is half done, so the same command finishes it later."""
    computer.models("first", "openai", "b")
    _changed_there(computer, "c", "b", "a")

    def full(*_: object) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as disk:
        disk.setattr(handler_model_setup, "write_first_choice", full)
        stopped = computer.models("cloud", "order", "openai", "--use", "cloud")
    assert stopped.exit_code == 1
    assert "now uses" not in stopped.output
    assert (_here(), read_first_choice()) == (["b", "a"], ("openai", "b"))

    again = computer.models("cloud", "order", "openai", "--use", "cloud")

    assert again.exit_code == 0, again.output
    assert (_here(), read_first_choice()) == (["c", "b", "a"], ("openai", "c"))


def test_a_change_on_the_web_is_shown_and_used_after_a_yes(computer: Computer) -> None:
    """R5, R9."""
    computer.models("cloud", "order", "openai")
    _changed_there(computer, "b", "a")

    for command in ("list", "cloud"):
        shown = computer.models(command).output
        assert "[cloud models: b, a]" in shown
        told = "On this computer: a, b. To use one list: onex --dev models cloud order openai"
        assert told in shown, shown
    assert _here() == ["a", "b"]

    result = computer.models("cloud", "order", "openai", typed="cloud\n")

    assert "They were changed in cloud dev." in result.output
    assert _here() == ["b", "a"]
    assert computer.sent() == NOTHING


def test_a_model_tried_first_goes_to_the_environment_in_use_with_its_version(
    computer: Computer,
) -> None:
    """R14, R1."""
    _changed_there(computer, "a", "b")  # version 2, the same models

    result = computer.models("first", "openai", "b")

    assert result.exit_code == 0, result.output
    assert "Delegation now tries OpenAI b first." in result.output
    assert "Cloud dev now uses the same models and order." in result.output
    assert _here() == _cloud(computer) == ["b", "a"]
    assert computer.sent() == {**NOTHING, "dev": 1}
    (write,) = computer.dev.heard_of("PATCH")
    assert json.loads(write.body) == {"models": ["b", "a"], "expected_version": 2}


def test_a_model_tried_first_does_not_win_over_a_change_there(
    computer: Computer,
) -> None:
    """R14, R3."""
    computer.models("cloud", "order", "openai")  # both sides have a, b
    _changed_there(computer, "a", "c")

    result = computer.models("first", "openai", "b")

    assert result.exit_code == 0, result.output
    assert "They are different on the two sides." in result.output
    assert (
        "Nothing was sent. Run: onex --dev models cloud order openai" in result.output
    )
    assert (_here(), _cloud(computer)) == (["b", "a"], ["a", "c"])
    assert computer.sent() == NOTHING


def test_first_without_a_new_order_asks_the_cloud_nothing(computer: Computer) -> None:
    """R14: no provider with ``--clear``, and a model that was first already."""
    before = computer.heard()

    for command in (("first", "openai", "a"), ("first", "--clear")):
        result = computer.models(*command)
        assert result.exit_code == 0, result.output
        assert "cloud" not in result.output.lower(), result.output

    assert computer.heard() == before


def test_a_cloud_without_models_is_not_told_as_changed_here(computer: Computer) -> None:
    """R15: onex never saw both sides agree, so it asks."""
    computer.dev.active("openai")[0]["models"] = []

    asked = computer.models("cloud", "order", "openai", typed="neither\n")

    assert "in cloud dev: none" in asked.output
    assert "They are different on the two sides." in asked.output, asked.output
    assert "changed on this computer" not in asked.output

    changed = computer.models("reorder", "openai", "b", "a")

    assert (
        "Nothing was sent. Run: onex --dev models cloud order openai" in changed.output
    )
    assert computer.sent() == NOTHING


@pytest.mark.parametrize("there", [True, False], ids=["in_cloud", "not_in_cloud"])
def test_no_command_is_named_when_the_account_is_not_told(
    computer: Computer, there: bool
) -> None:
    """R16: ``models cloud order`` stops for the same reason, now and later."""
    computer.dev.whoami_answer = (404, "{}")
    if not there:
        computer.dev.rows.clear()

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert "cloud order" not in result.output, result.output
    if there:
        assert "Your new OpenAI models were not sent." in result.output
        shown = computer.models("list").output
        assert "On this computer: b, a." in shown, shown
        assert "cloud order" not in shown, shown
    else:
        assert "cloud" not in result.output.lower(), result.output
    assert computer.sent() == NOTHING


@pytest.mark.parametrize("why", ["gone", "no_route"])
def test_no_command_is_named_when_the_change_cannot_be_made_there(
    computer: Computer, why: str
) -> None:
    """R16: the key is taken out while onex sends, or the server has no route for it."""
    computer.dev.refuse_write = (
        404,
        {"detail": "inference credential not found" if why == "gone" else "Not Found"},
    )

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    said = "is no longer in cloud dev" if why == "gone" else "cannot do this yet"
    assert said in result.output, result.output
    assert "cloud order" not in result.output, result.output


def test_a_refused_cloud_key_names_the_new_key_first(computer: Computer) -> None:
    """R16: the order can be sent once a new cloud key is there."""
    computer.dev.list_answer = (401, "{}")

    result = computer.models("reorder", "openai", "b", "a")

    said = result.output
    assert "paste a new one" in said, said
    assert "Then run: onex --dev models cloud order openai" in said, said


def test_on_prod_the_named_command_has_no_flag(computer: Computer) -> None:
    """R17: for a customer, plain ``onex`` is the environment in use."""
    computer.use("prod")
    computer.onex.keep_cloud_key("prod")
    computer.clouds["prod"].add("openai", ["a", "c"])

    changed = computer.models("reorder", "openai", "b", "a")
    shown = computer.models("list")

    assert "Nothing was sent. Run: onex models cloud order openai" in changed.output
    assert "To use one list: onex models cloud order openai" in shown.output
    assert "onex --" not in changed.output + shown.output
    assert computer.sent() == NOTHING


def test_a_stale_version_is_refused_and_asked_about_again(computer: Computer) -> None:
    """R4: the web changes them between the question and the answer."""
    computer.models("cloud", "order", "openai")
    _changed_there(computer, "b", "a")

    def meanwhile() -> None:
        computer.dev.meanwhile = None
        _changed_there(computer, "c")

    computer.dev.meanwhile = meanwhile

    result = computer.models("cloud", "order", "openai", typed="here\nneither\n")

    assert result.exit_code == 0, result.output
    assert "The models changed somewhere else at the same time." in result.output
    assert "in cloud dev: c" in result.output
    assert (_here(), _cloud(computer)) == (["a", "b"], ["c"])
    assert computer.sent() == {**NOTHING, "dev": 1}


@pytest.mark.parametrize("problem", ["list", "write", "dropped"])
def test_a_cloud_with_a_problem_leaves_the_change_here(
    computer: Computer, problem: str
) -> None:
    """R6."""
    if problem == "list":
        computer.dev.list_answer = (500, "{}")
    elif problem == "write":
        computer.dev.refuse_write = (422, {"detail": "Too many models"})
    else:
        computer.dev.drop_before_write = True

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert _here() == ["b", "a"]
    assert ". Run: onex --dev models cloud order openai" in result.output  # R17
    assert "now uses" not in result.output
    assert computer.sent() == {**NOTHING, "dev": int(problem != "list")}


@pytest.mark.parametrize("why", ["signed_out", "own_models", "not_there", "old"])
def test_nothing_about_a_cloud_that_is_not_used(computer: Computer, why: str) -> None:
    """R7."""
    if why == "signed_out":
        computer.sign_out()
    elif why == "own_models":
        write_model_scope("local")
    elif why == "not_there":
        computer.dev.rows.clear()
    else:
        computer.dev.old = True

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert _here() == ["b", "a"]
    assert "cloud" not in result.output.lower(), result.output
    assert computer.sent() == NOTHING


def test_a_key_removed_here_stays_in_the_cloud_and_onex_says_so(
    computer: Computer,
) -> None:
    """R8; the key is in onex's secret store too, as ``onex models add`` keeps it."""
    asyncio.run(
        LocalByokCredentialStore().set_secret("llm.openai.api_key", "planted-value")
    )

    result = computer.models("remove", "openai")

    assert result.exit_code == 0, result.output
    assert "Your OpenAI key is still in cloud dev" in result.output
    assert "Provider API Keys" in result.output
    assert computer.dev.active("openai")
    assert computer.sent() == NOTHING


@pytest.mark.parametrize("why", ["no_list", "no_account"])
def test_a_key_removed_here_names_no_command_that_needs_it(
    computer: Computer, why: str
) -> None:
    """R16, R8."""
    asyncio.run(
        LocalByokCredentialStore().set_secret("llm.openai.api_key", "planted-value")
    )
    if why == "no_list":
        computer.dev.list_answer = (500, "{}")
    else:
        computer.dev.whoami_answer = (404, "{}")

    result = computer.models("remove", "openai")

    assert result.exit_code == 0, result.output
    said = (
        "onex does not know if your OpenAI key is still there."
        if why == "no_list"
        else "Your OpenAI key is still in cloud dev"
    )
    assert said in result.output, result.output
    assert "cloud order" not in result.output, result.output


def test_without_a_terminal_a_side_must_be_named(computer: Computer) -> None:
    """R10."""
    _changed_there(computer, "b", "a")
    computer.terminal(False)

    refused = computer.models("cloud", "order", "openai")
    assert refused.exit_code == 1
    assert "name a side with --use" in refused.output
    assert (_here(), computer.sent()) == (["a", "b"], NOTHING)

    named = computer.models("cloud", "order", "openai", "--use", "here")
    assert named.exit_code == 0, named.output
    assert _here() == _cloud(computer) == ["a", "b"]


def test_a_store_that_cannot_be_read_does_not_stop_the_command(
    computer: Computer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R11: the comparison with the cloud is left out and said; the change is made."""

    def broken(_provider: str) -> tuple[str, ...]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(handler_cloud_provider_sync, "_models_here", broken)

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert _here() == ["b", "a"]
    assert "onex could not compare it with your cloud." in result.output
    assert computer.sent() == NOTHING


def test_a_model_that_the_key_here_cannot_use_is_named_and_left_out(
    computer: Computer,
) -> None:
    """R12."""
    _changed_there(computer, "only-there", "c", "b")

    result = computer.models("cloud", "order", "openai", typed="cloud\n")

    assert result.exit_code == 0, result.output
    assert _here() == ["c", "b"]
    assert (
        "Not taken over: only-there. OpenAI does not list it for your key on this computer."
        in result.output
    )
    assert "This computer now uses the other models of cloud dev." in result.output
    assert "now uses the models of" not in result.output
    assert _cloud(computer) == ["only-there", "c", "b"]
    assert computer.sent() == NOTHING


def test_a_provider_in_one_place_only_says_where_to_look(computer: Computer) -> None:
    computer.dev.add("anthropic", ["m"])

    result = computer.models("cloud", "order", "anthropic")

    assert result.exit_code == 1
    assert "is not set up both on this computer and in cloud dev." in result.output
    assert "Nothing was changed. Look with: onex --dev models cloud" in result.output
    assert computer.sent() == NOTHING


def test_without_the_providers_list_nothing_is_taken_over(
    computer: Computer, lists: dict[str, list[str] | None]
) -> None:
    """R13."""
    lists["openai"] = None
    _changed_there(computer, "c", "b")

    result = computer.models("cloud", "order", "openai", typed="cloud\n")

    assert result.exit_code == 1
    assert "could not read the models that OpenAI lists" in result.output
    assert "Nothing was changed." in result.output
    assert _here() == ["a", "b"]
    assert computer.sent() == NOTHING


@pytest.mark.parametrize(
    "command",
    [
        ("list",),
        ("cloud",),
        ("cloud", "order", "openai"),
        ("cloud", "add", "openai"),
        ("reorder", "openai", "b", "a"),
    ],
    ids=" ".join,
)
def test_a_cloud_key_that_may_not_read_the_list_is_no_passing_problem(
    computer: Computer, command: tuple[str, ...]
) -> None:
    """R18."""
    computer.dev.list_answer = (403, '{"detail": "Forbidden"}')

    result = computer.models(*command)

    assert "did not accept your cloud key" in result.output, result.output
    assert "paste a new one" in result.output
    assert "Try again" not in result.output
    assert "had a problem" not in result.output
    assert computer.sent() == NOTHING


@pytest.mark.parametrize("stop", [ModelSetupRefusedError("no"), KeyboardInterrupt()])
@pytest.mark.parametrize("write", [1, 2, 3])
def test_taking_over_the_clouds_list_is_done_whole_or_not_at_all(
    computer: Computer,
    monkeypatch: pytest.MonkeyPatch,
    write: int,
    stop: BaseException,
) -> None:
    """R19: one model is new, one is gone and the order is another."""
    _changed_there(computer, "c", "b")
    store, writes = handler_model_keys._write_model_list, []

    def stopped(provider: str, models: tuple[str, ...]) -> tuple[str, ...]:
        writes.append(models)
        if len(writes) == write:
            raise stop
        return store(provider, models)

    monkeypatch.setattr(handler_model_keys, "_write_model_list", stopped)

    result = computer.models("cloud", "order", "openai", typed="cloud\n")

    whole = result.exit_code == 0
    assert _here() == (["c", "b"] if whole else ["a", "b"]), result.output
    assert result.output.count("first tried first: c, b") == int(whole)
    assert ("This computer now uses the models of cloud dev." in result.output) is whole
    assert computer.sent() == NOTHING


@pytest.mark.parametrize("stop", [ModelSetupRefusedError("no"), KeyboardInterrupt()])
def test_a_list_that_is_not_taken_over_keeps_the_choice(
    computer: Computer, monkeypatch: pytest.MonkeyPatch, stop: BaseException
) -> None:
    """R19, R21."""
    computer.models("first", "openai", "b")
    _changed_there(computer, "c", "b", "a")

    def stopped(_provider: str, _models: tuple[str, ...]) -> tuple[str, ...]:
        raise stop

    monkeypatch.setattr(handler_model_keys, "_write_model_list", stopped)

    result = computer.models("cloud", "order", "openai", "--use", "cloud")

    assert result.exit_code == 1, result.output
    assert (_here(), read_first_choice()) == (["b", "a"], ("openai", "b"))


def test_the_same_list_from_someone_else_is_no_conflict(computer: Computer) -> None:
    """R20."""

    def meanwhile() -> None:
        computer.dev.meanwhile = None
        _changed_there(computer, "b", "a")

    computer.dev.meanwhile = meanwhile

    result = computer.models("reorder", "openai", "b", "a")

    assert result.exit_code == 0, result.output
    assert "Cloud dev now uses the same models and order." in result.output
    assert "changed somewhere else" not in result.output
    assert (_here(), _cloud(computer)) == (["b", "a"], ["b", "a"])
    assert computer.sent() == {**NOTHING, "dev": 1}
