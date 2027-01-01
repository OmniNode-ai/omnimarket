# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3, the CLI half: one state, kept in one place and never believed when it is stale (OMN-28703).

The TUI half is in tests/unit/nodes/node_onex_setup_effect/test_onex_connect_tui_matches_cli_omn28703.py.
"""

from __future__ import annotations

import os
import signal
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_cloud import cloud_group
from tests.nodes.node_own_computer_connect_effect.conftest import (
    Computer,
    Terminal,
)
from tests.nodes.node_own_computer_connect_effect.stand_ins import (
    StandInCloud,
    StandInModelServer,
    until,
    write_environments,
)

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("stub_provider_quota_reader")]


def _status() -> str:
    return CliRunner().invoke(cloud_group, ["status"]).output


def test_onex_connect_tui_matches_cli_the_cli_reads_what_an_app_connected(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        assert "This computer is not connected to the cloud." in _status()
        run = computer.connect()
        assert (
            "This computer is connected to cloud dev: m on mine answers the cloud tasks"
            in _status()
        )
        # And the other way: the CLI ends the connection the app holds.
        said = CliRunner().invoke(cloud_group, ["disconnect"])
        assert said.exit_code == 0, said.output
        assert run.ended().reason == "disconnected"
        assert "This computer is not connected to the cloud." in _status()
        assert cloud.offered() == []


def test_onex_connect_tui_matches_cli_a_second_connection_is_told_of_the_first(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        attached = len(cloud.heard_at("attach"))
        assert computer.connect(wait=False).ended().reason == "already_connected"
        second = Terminal("connect", terminal=False)
        assert second.ends() == 1
        assert "already connected" in second.said
        assert len(cloud.heard_at("attach")) == attached
        assert computer.state() == "connected"


def test_onex_connect_tui_matches_cli_a_killed_connection_is_not_believed(
    computer: Computer, cloud: StandInCloud
) -> None:
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.reads("answers the cloud tasks"), window.said
        os.killpg(window.process.pid, signal.SIGKILL)
        window.process.wait(10)
    assert '"state": "connected"' in (computer.onex / "own-computer.json").read_text()
    said = _status()
    assert "This computer is not connected" in said
    assert "900 seconds" in said
    assert (
        "900 seconds" in CliRunner().invoke(cloud_group, ["connect", "--help"]).output
    )


def test_onex_connect_tui_matches_cli_the_connection_stays_with_its_environment(
    computer: Computer,
    cloud: StandInCloud,
    certificate: tuple[Path, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with StandInCloud(certificate) as staging, StandInModelServer(["m"]) as server:
        write_environments(
            tmp_path / "environments.json", {"dev": cloud, "staging": staging}
        )
        computer.sign_in("staging", staging)
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        monkeypatch.setenv("ONEX_ENV", "staging")
        assert "connected to cloud dev" in _status()
        task = cloud.send_task(computer.name)
        assert until(lambda: cloud.answer_to(task))
        # Signing out of the other environment leaves this connection alone.
        out = Terminal(group="logout", terminal=False)
        assert out.ends() == 0, out.said
        assert computer.state() == "connected"
        assert cloud.offered() == ["m"]
        assert staging.heard_at("gateway-token") == []


@pytest.mark.parametrize("words", ["status", "connect", "disconnect"])
def test_onex_connect_tui_matches_cli_when_the_connection_file_cannot_be_read(
    computer: Computer, cloud: StandInCloud, words: str
) -> None:
    """After an onex that ended abruptly, whether one still holds the connection is not known."""
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        OwnComputerRecord,
    )

    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        connected = computer.record()
        run.stop()
        run.ended()
        OwnComputerRecord(computer.onex).write(connected)
        cloud.heard.clear()
        lock = computer.onex / "own-computer.lock"
        lock.chmod(0)
        window = Terminal(words, terminal=False)
        code = window.ends()
    assert "Traceback" not in window.said, window.said[-600:]
    said = f"onex cannot read the connection file {lock} (Permission denied)"
    assert window.said.count(said) == 1, window.said
    if words == "status":  # and the rest of what this command says
        assert len(window.said.strip().splitlines()) > 1, window.said
    else:
        assert code == 1
    assert cloud.heard_at("gateway-token") == []


def test_onex_connect_tui_matches_cli_when_the_connection_file_cannot_be_written(
    computer: Computer, cloud: StandInCloud
) -> None:
    """A disconnect is asked for in that file: the person is told that it was not."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        computer.connect()
        lock = computer.onex / "own-computer.lock"
        lock.chmod(0o400)
        window = Terminal("disconnect", terminal=False)
        assert window.ends() == 1, window.said
        assert "Traceback" not in window.said, window.said[-600:]
        assert f"onex cannot write the connection file {lock}" in window.said
        assert computer.state() == "connected"


def test_onex_connect_tui_matches_cli_when_the_connection_file_cannot_be_opened(
    computer: Computer, cloud: StandInCloud
) -> None:
    """Something else is in its place: a connect ends in one sentence and sends nothing."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        lock = computer.onex / "own-computer.lock"
        lock.mkdir()
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.ends() == 1, window.said
    assert "Traceback" not in window.said, window.said[-600:]
    assert "onex cannot open the connection file" in window.said
    assert cloud.heard == []


def test_onex_connect_tui_matches_cli_when_the_sign_out_cannot_read_the_connection_file(
    computer: Computer, cloud: StandInCloud
) -> None:
    """The person is signed out all the same, and hears that a connection may still run."""
    from omnimarket.nodes.node_onex_sign_in_effect.handlers.sign_in_session_store import (
        StoreSignInSession,
    )
    from omnimarket.nodes.node_own_computer_connect_effect.handlers.handler_own_computer_state import (
        OwnComputerRecord,
    )

    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        run = computer.connect()
        connected = computer.record()
        run.stop()
        run.ended()
        OwnComputerRecord(computer.onex).write(connected)
        lock = computer.onex / "own-computer.lock"
        lock.chmod(0)
        window = Terminal(group="logout", terminal=False)
        code = window.ends()
    assert "Traceback" not in window.said, window.said[-600:]
    said = (
        "This computer may still be connected to the cloud, as onex cannot read the "
        f"connection file {lock} (Permission denied)"
    )
    assert window.said.count(said) == 1, window.said
    assert "Signed out of" in window.said
    assert StoreSignInSession(onex_home=computer.onex).load("dev") is None
    # As when the server did not confirm the sign-out: it is said, and the command has done its work.
    assert code == 0


def test_onex_connect_tui_matches_cli_when_a_paused_connection_outlives_the_sign_out(
    computer: Computer, cloud: StandInCloud
) -> None:
    """Ctrl+Z on `onex cloud connect`: it holds the connection and cannot hear the request to end."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        held = Terminal("connect")
        assert held.reads("Connect?"), held.said
        held.types("y\n")
        assert held.reads("answers the cloud tasks"), held.said
        os.kill(held.process.pid, signal.SIGSTOP)
        window = Terminal(group="logout", terminal=False)
        assert window.ends() == 0, window.said
        assert held.process.poll() is None
        os.kill(held.process.pid, signal.SIGCONT)
    said = "This computer may still be connected to the cloud"
    assert window.said.count(said) == 1, window.said
    assert "Signed out of" in window.said


def test_onex_connect_tui_matches_cli_when_only_the_delivery_file_cannot_be_opened(
    computer: Computer, cloud: StandInCloud
) -> None:
    """It points to a place that is gone. The sentence names it, and not the lock file."""
    with StandInModelServer(["m"]) as server:
        computer.save_server("mine", server.url, ["m"])
        store = computer.onex / "own-computer-delivery.sqlite3"
        store.symlink_to(computer.home / "gone" / store.name)
        window = Terminal("connect")
        assert window.reads("Connect?"), window.said
        window.types("y\n")
        assert window.ends() == 1, window.said
    assert "Traceback" not in window.said, window.said[-600:]
    assert store.name in window.said
    assert "own-computer.lock" not in window.said
    assert cloud.heard == []
