# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC3, the CLI half: one state, kept in one place and never believed when it is stale (OMN-28703).

The TUI half is open: the TUI does not call these functions yet.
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
