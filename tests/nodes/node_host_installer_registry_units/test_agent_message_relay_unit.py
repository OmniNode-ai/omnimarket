# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_host_installer_registry_units: the Agent Hub relay is a declared long-running unit (OMN-26583).

The relay between the loopback Agent Hub room and the agent message topic ran as a bounded hand command, ended, and left
the topic quiet. ``agent-message-relay-systemd`` declares it: a Type=simple service restarted on failure, running the
relay module, whose settings come from the unit's environment file.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_agent_message_client_effect import (
    runtime_agent_hub_relay as relay,
)
from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    HandlerRegistryUnits,
    load_units,
)
from omnimarket.nodes.node_host_installer_registry_units.models.model_registry_units import (
    ModelRegistryUnitsRequest,
)
from tests.nodes.node_host_installer_registry_units import (
    test_registry_units_systemd as base,
)

pytestmark = pytest.mark.unit

UNIT = "agent-message-relay-systemd"
FULL = {
    "ONEX_AGENT_HUB_URL": "http://127.0.0.1:18790",
    "ONEX_AGENT_HUB_TOKEN_FILE": "/hub/secret.token",
    "ONEX_AGENT_HUB_BUS_TO": "peer-lane",
    "ONEX_AGENT_HUB_THREAD": "t-1",
}


@pytest.fixture(autouse=True)
def linux_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        f"{base.HANDLER}.interpreter_present", lambda path: path == base.LINUX_PYTHON
    )
    monkeypatch.setattr(
        "shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None
    )


def render(tmp_path: Path) -> str:
    request = ModelRegistryUnitsRequest.model_validate(
        {
            "unit": UNIT,
            "home": str(tmp_path / "home"),
            "registry_root": str(tmp_path / "omni"),
            "ledger_host_name": "h-example",
            "ledger_path": "/example/ledger/rows.md",
            "appender_root": "/example/internal",
            "workspace_config_root": str(tmp_path / "workspace-config"),
        }
    )
    service, _timer = HandlerRegistryUnits(base.Recorder()).render_systemd(
        request, load_units()[UNIT], tmp_path / "omni", "/usr/bin/uv", base.LINUX_PYTHON
    )
    return service


def test_the_relay_unit_is_declared_long_running_and_restarted(tmp_path: Path) -> None:
    lines = render(tmp_path).splitlines()
    assert "Type=simple" in lines
    assert "Restart=on-failure" in lines
    assert "Type=oneshot" not in lines


def test_the_relay_unit_runs_the_relay_module_from_the_host_environment_file(
    tmp_path: Path,
) -> None:
    service = render(tmp_path)
    assert (
        '"-m" "omnimarket.nodes.node_agent_message_client_effect.runtime_agent_hub_relay"'
        in service
    )
    assert "agent-message-relay.env" in service
    assert "ONEX_AGENT_MESSAGE_BUS_LANE=dev" in service


def test_the_declared_entry_file_is_the_module_the_unit_runs() -> None:
    unit = load_units()[UNIT]
    assert "src/" + unit["module"].replace(".", "/") + ".py" == unit["entry_file"]
    assert Path(unit["entry_file"]).is_file()


def test_the_relay_arguments_join_the_hub_to_the_topic(tmp_path: Path) -> None:
    argv = relay.relay_argv(FULL, str(tmp_path))
    assert argv[0] == "relay-agent-hub"
    assert argv[argv.index("--hub-url") + 1] == FULL["ONEX_AGENT_HUB_URL"]
    assert argv[argv.index("--bus-to") + 1] == "peer-lane"
    assert argv[argv.index("--state-file") + 1] == str(tmp_path / "relay-state.json")
    assert argv[argv.index("--interval") + 1] == "5"
    assert argv[argv.index("--bus-lane") + 1] == "dev"


@pytest.mark.parametrize("name", sorted(FULL))
def test_a_missing_variable_is_refused_by_name(name: str, tmp_path: Path) -> None:
    environ = {k: v for k, v in FULL.items() if k != name}
    with pytest.raises(ValueError, match=name):
        relay.relay_argv(environ, str(tmp_path))


def test_main_exits_2_naming_the_missing_variables(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    for name in FULL:
        monkeypatch.delenv(name, raising=False)
    assert relay.main(["--state-dir", str(tmp_path)]) == 2
    err = capsys.readouterr().err
    assert all(name in err for name in FULL)


def test_probe_reports_missing_without_a_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in FULL:
        monkeypatch.delenv(name, raising=False)
    assert relay.main(["--probe"]) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["probe"] == "ok"
    assert answer["missing"] == sorted(FULL)


def test_main_runs_the_relay_command_and_returns_its_exit_code(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from omnimarket.nodes.node_agent_message_client_effect import cli

    seen: list[list[str]] = []

    def fake_group(*, args: list[str], **_kw: object) -> None:
        seen.append(args)
        raise SystemExit(3)

    monkeypatch.setattr(cli, "agent_message_group", fake_group)
    for name, value in FULL.items():
        monkeypatch.setenv(name, value)
    assert relay.main(["--state-dir", str(tmp_path)]) == 3
    assert len(seen) == 1
    assert seen[0][0] == "relay-agent-hub"
