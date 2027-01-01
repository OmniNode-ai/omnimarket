# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC5 of OMN-28703: each sentence about a connection that ended names a step."""

from __future__ import annotations

import re

import pytest

from omnimarket.models.model_own_computer import EnumOwnComputerReason as Reason
from omnimarket.models.model_own_computer import ModelOwnComputerRecord
from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
    own_computer_words,
    reason_words,
)
from tests.nodes.node_own_computer_connect_effect.conftest import (
    Computer,
    Terminal,
    until,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
)

#: These say how it is; there is nothing the person has to do.
_NO_STEP = {
    Reason.DISCONNECTED,
    Reason.NOT_AGREED,
    Reason.STOPPED_ABRUPTLY,
}
#: What a person can do, as the sentences say it.
_STEP = re.compile(
    r"\b(Run|run|Start|Save|save|Load|Choose|Check|Ask|Update|Sign in)\b"
)
#: The end that most sentences share. These have no step but this one.
_AGAIN = " To try again, "
_ONLY_AGAIN = {Reason.CLOUD_AWAY, Reason.SERVER_SILENT}


def _said(reason: Reason, *, app: bool = False) -> str:
    return reason_words(
        reason,
        ModelOwnComputerRecord(
            computer_id="onex-0123456789abcdef",
            environment="dev",
            server="mine",
            model="m",
        ),
        app=app,
    )


@pytest.mark.parametrize("reason", [one for one in Reason if one not in _NO_STEP])
def test_onex_connect_away_says_so_and_what_to_do_next(reason: Reason) -> None:
    said, again, _ = _said(reason).partition(_AGAIN)
    if reason in _ONLY_AGAIN:
        assert again, said
    else:
        assert _STEP.search(said), said


@pytest.mark.parametrize("reason", list(Reason))
def test_onex_connect_away_says_so_with_a_command_for_its_environment(
    reason: Reason,
) -> None:
    """Without --dev the command means prod, where it is refused."""
    said = _said(reason)
    assert "onex cloud connect" not in said, said


@pytest.mark.parametrize(
    # Where it is not offered the onex TUI shows no n, so nobody meets that sentence there.
    "reason",
    [one for one in Reason if one is not Reason.NOT_OFFERED_HERE],
)
def test_onex_connect_tui_matches_cli_without_a_terminal_command(
    reason: Reason,
) -> None:
    """The person is in the onex TUI: its own keys and commands are named there."""
    said = _said(reason, app=True)
    assert not re.search(r"\bonex (--|cloud|login)", said), said
    if "onex --dev" in _said(reason):
        assert re.search(r"/login|press n in /config", said), said


def test_onex_connect_away_says_so_after_the_key_was_replaced(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The new key counts at once: the server is asked with it, and the connection stays."""
    with StandInModelServer(["m"], key="first-key") as server:
        computer.save_server("mine", server.url, ["m"], key="first-key")
        computer.connect()
        server.key = "second-key"
        computer.save_server("mine", server.url, ["m"], key="second-key")
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
        answer = cloud.answer_to(task)
        assert answer is not None
        assert not answer["error_message"], answer
        assert computer.state() == "connected"


def test_onex_connect_away_says_so_when_the_key_runs_out_without_a_task(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"], key="first-key") as server:
        computer.save_server("mine", server.url, ["m"], key="first-key")
        computer.connect()
        server.key = "second-key"
        assert until(lambda: computer.state() == "not_connected")
        assert cloud.offered() == []
        said = own_computer_words(computer.record())
        assert "mine refused its saved key. Save mine again with its new key." in said
        server.key = "first-key"
        assert until(lambda: computer.state() == "connected")


@pytest.mark.parametrize(
    ("servers", "words", "sentence"),
    [
        ({}, (), "No model server of your own is saved."),
        (
            {"one": ["m"], "two": ["m"]},
            (),
            "Name the server: onex --dev cloud connect <server>. Yours are: one, two.",
        ),
        ({"one": ["m"]}, ("three",), "three is not one of your saved model servers."),
        ({"one": ["m", "n"]}, ("one",), "Saved for one: m, n."),
        ({"one": ["m"]}, ("one", "--model", "x"), "x is not a saved model of one."),
    ],
    ids=["none", "several", "unknown_server", "several_models", "unknown_model"],
)
def test_onex_connect_asks_first_which_server_and_model(
    computer: Computer,
    cloud: StandInCloud,
    servers: dict[str, list[str]],
    words: tuple[str, ...],
    sentence: str,
) -> None:
    for name, models in servers.items():
        computer.save_server(name, "http://127.0.0.1:9", models)
    window = Terminal("connect", *words)
    assert window.ends() == 1
    assert sentence in " ".join(window.said.split())
    assert "Traceback" not in window.said
    assert cloud.heard == []


@pytest.mark.parametrize(
    "model",
    ["模型/own-3:8b", "m" * 200, "[bold]{model}[/bold]"],
    ids=["script", "long", "signs"],
)
def test_onex_connect_asks_first_with_the_whole_name_of_the_model(
    computer: Computer, cloud: StandInCloud, model: str
) -> None:
    with StandInModelServer([model]) as server:
        computer.save_server("mine", server.url, [model])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        assert model in "".join(window.said.split("\n"))
        window.types("y\n")
        assert window.reads("This computer is connected to"), window.said
        assert cloud.offered() == [model]
        window.types("\x03")
        assert window.ends() == 0, window.said
