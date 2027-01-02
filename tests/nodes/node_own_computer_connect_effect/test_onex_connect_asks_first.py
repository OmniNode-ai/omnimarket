# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC4: off by default, and onex asks first (OMN-28703). Real onex processes on a real terminal."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from tests.nodes.node_own_computer_connect_effect.conftest import (
    Computer,
    Terminal,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    write_environments,
)

pytestmark = pytest.mark.unit

QUESTION = "Cloud tasks of this account can go to this computer, and m will then answer them. Connect?"


def _one_line(said: str) -> str:
    return " ".join(said.split())


def test_onex_connect_asks_first_and_remembers_the_yes_for_that_server_and_model_only(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m", "n"]) as server:
        computer.save_server("mine", server.url, ["m", "n"])
        window = Terminal("connect", "mine", "--model", "m")
        assert window.reads("Connect?"), window.said
        assert QUESTION in _one_line(window.said)
        assert cloud.heard == []
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        assert cloud.offered() == ["m"]
        window.types("\x03")
        assert window.ends() == 0, window.said
        # The same server and model: no question, even without a terminal.
        again = Terminal("connect", "mine", "--model", "m")
        assert again.reads("can answer with"), again.said
        assert "Connect?" not in again.said
        again.types("\x03")
        assert again.ends() == 0, again.said
        heard = len(cloud.heard)
        # Another model: asked again.
        other = Terminal("connect", "mine", "--model", "n")
        assert other.reads("and n will then answer them. Connect?"), other.said
        other.types("n\n")
        other.ends()
        # The same name for another server: asked again.
        computer.save_server("mine", f"{server.url}/other", ["m"])
        moved = Terminal("connect", "mine", "--model", "m")
        assert moved.reads("Connect?"), moved.said
        moved.types("n\n")
        moved.ends()
        assert len(cloud.heard) == heard


@pytest.mark.parametrize("answer", ["n\n", "\n", "\x03", "\x04"])
def test_onex_connect_asks_first_and_sends_nothing_without_a_yes(
    computer: Computer, cloud: StandInCloud, answer: str
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        # Python loses a Ctrl-C that comes within a millisecond of the question; nobody is that fast.
        time.sleep(0.5)
        window.types(answer)
        window.ends()
        assert server.heard == []
    assert cloud.heard == []
    assert computer.state() == "not_connected"


def test_onex_connect_asks_first_and_sends_nothing_without_a_terminal(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = Terminal("connect", terminal=False)
        assert run.ends() == 1
        said = _one_line(run.said)
        assert "no terminal to ask in" in said
        assert "Run onex --dev cloud connect in a terminal." in said
    assert cloud.heard == []


def test_onex_connect_asks_first_in_the_node_itself(
    computer: Computer, cloud: StandInCloud
) -> None:
    """An app that forgets the question connects nothing."""
    import asyncio

    from omnimarket.models.model_own_computer import (
        ModelOwnComputerConnectRequest,
    )
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_cli import (
        create_own_computer_container,
    )
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_connect import (
        HandlerOwnComputerConnect,
        OwnComputerSwitch,
    )

    ended = asyncio.run(
        HandlerOwnComputerConnect(
            create_own_computer_container(computer.onex, OwnComputerSwitch())
        ).handle(ModelOwnComputerConnectRequest(onex_home=computer.onex, yes=None))
    )
    assert ended.reason == "not_agreed"
    assert cloud.heard == []


@pytest.mark.parametrize("trouble", ["signed_out", "open_to_others"])
def test_onex_connect_asks_first_for_a_sign_in_it_can_use(
    computer: Computer, cloud: StandInCloud, trouble: str
) -> None:
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )

    store = StoreSignInSession(onex_home=computer.onex)
    if trouble == "signed_out":
        store.clear("dev")
    else:
        store.credentials_path.chmod(0o644)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = Terminal("connect", terminal=False)
        assert run.ends() == 1
    wanted = "onex --dev login" if trouble == "signed_out" else "credentials.json"
    assert wanted in _one_line(run.said)
    assert "Traceback" not in run.said
    assert cloud.heard == []


@pytest.mark.parametrize("name", ["prod", "staging"])
def test_onex_connect_asks_first_only_where_it_is_offered(
    computer: Computer, cloud: StandInCloud, tmp_path: Path, name: str
) -> None:
    """Plain ``onex`` means prod: refused before the question, although the person is signed in."""
    write_environments(tmp_path / "environments.json", {name: cloud})
    computer.sign_in(name)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.ends(20) == 1, window.said
        assert "Connect?" not in window.said
        assert _one_line(window.said) == (
            "Error: Connecting this computer works in cloud dev only for now: run "
            "onex --dev cloud connect."
        )
        assert server.heard == []
    assert cloud.heard == []


def test_onex_connect_asks_first_and_the_node_itself_refuses_another_environment(
    computer: Computer, cloud: StandInCloud, tmp_path: Path
) -> None:
    """An app that skips the command's own check connects nothing outside the named environments."""
    write_environments(tmp_path / "environments.json", {"dev": cloud, "prod": cloud})
    computer.sign_in("prod")
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        ended = computer.connect(wait=False, environment="prod").ended()
        assert ended.reason == "not_offered_here"
        assert server.heard == []
    assert cloud.heard == []


def test_onex_connect_asks_first_and_a_switched_off_node_connects_nothing(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        ended = computer.connect(wait=False, enabled=False).ended()
        assert ended.reason == "switched_off"
        assert server.heard == []
    assert cloud.heard == []


@pytest.mark.parametrize("fresh", [False, True])
def test_onex_connect_asks_first_and_works_after_a_damaged_state_file(
    computer: Computer, cloud: StandInCloud, fresh: bool
) -> None:
    """The yes in the file is lost, so it is asked for again; the server is not blamed. The cloud may
    still count a session that only a fresh file named, and the end says so."""
    path = computer.onex / "own-computer.json"
    path.write_text('{"computer_id": "onex-')
    if not fresh:
        os.utime(path, (time.time() - 1000,) * 2)
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("can answer with"), window.said
        window.types("\x03")
        assert window.ends() == int(fresh), window.said
        assert ("for up to 900 seconds" in window.said) is fresh
    assert cloud.computers() == {computer.name}
