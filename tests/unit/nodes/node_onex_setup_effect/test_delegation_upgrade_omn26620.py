# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A home upgraded with delegation already on is repaired (OMN-26620).

The old setup is ``onex@omninode-tools`` 0.3.3 beside the legacy
``onex-delegation`` plugin, both enabled. The stand-in Claude Code is the one the
plugin switch tests use.
"""

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    read_switches,
    write_switches,
)
from omnimarket.nodes.node_onex_setup_effect import cli_delegation as cli
from omnimarket.nodes.node_onex_update_effect.handlers.handler_onex_update import (
    HandlerOnexUpdate,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    offline,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_plugin_omn26620 import (
    CUSTOMER,
    DEVELOPER,
    LEGACY,
    machine,
)

__all__ = ["machine", "offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_UPDATE = ["plugin", "update", CUSTOMER, "--scope", "user"]
_UNINSTALL = ["plugin", "uninstall", LEGACY, "--scope", "user", "--keep-data"]


def _ships(env) -> None:
    """The build's marketplace ships the plugin at the version in ``package``."""
    manifest = env.root / "package/.claude-plugin/marketplace.json"
    manifest.write_text(
        json.dumps({"plugins": [{"name": "onex", "source": "./"}]}),
    )


def _installed(env, version: str, *, hook: bool) -> None:
    """Point the customer registration at an older cached plugin."""
    old = env.root / "old-cache" / version
    (old / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (old / ".claude-plugin/plugin.json").write_text(
        json.dumps({"name": "onex", "version": version})
    )
    if hook:
        (old / "hooks").mkdir(exist_ok=True)
        (old / "hooks/hooks.json").write_text(
            (env.root / "package/hooks/hooks.json").read_text()
        )
    registry = env.root / "plugins/installed_plugins.json"
    data = json.loads(registry.read_text())
    data["plugins"][CUSTOMER][0].update(installPath=str(old), version=version)
    registry.write_text(json.dumps(data))


def _old_home(env) -> None:
    env.configure({CUSTOMER: True, LEGACY: True})
    _ships(env)
    _installed(env, "0.3.3", hook=False)
    env.mask = True


@pytest.mark.parametrize("case", ["two_plugins", "old_version", "legacy_only"])
def test_an_old_setup_is_never_reported_on(machine, case):
    if case == "two_plugins":
        _old_home(machine)
    elif case == "old_version":
        machine.configure({CUSTOMER: True})
        _ships(machine)
        _installed(machine, "0.3.3", hook=True)
    else:
        machine.configure({LEGACY: True})
        _ships(machine)
    code, doc = machine.run("status")
    assert code == 0, doc
    assert doc["status"] == "off", doc
    assert doc["plugin"] == "off", doc
    assert doc["repair"] == "needed", doc
    assert machine.calls() == []  # status still runs no claude


@pytest.mark.parametrize(
    "case", ["current", "switched_off", "developer", "no_marketplace"]
)
def test_other_homes_are_left_alone(machine, case):
    if case == "current":
        machine.configure({CUSTOMER: True})
        _ships(machine)
    elif case == "switched_off":
        machine.configure({CUSTOMER: False})
        _ships(machine)
        _installed(machine, "0.3.3", hook=True)
    elif case == "developer":
        machine.configure({DEVELOPER: True, LEGACY: True})
        _ships(machine)
        machine.hook = machine.mask = True
    else:
        machine.configure({CUSTOMER: True})
        _installed(machine, "0.3.3", hook=True)
    _, doc = machine.run("status")
    assert "repair" not in doc, doc
    assert doc["status"] == ("off" if case == "switched_off" else "on"), doc


@pytest.mark.parametrize("hook", [False, True])
def test_on_repairs_the_old_setup(machine, hook):
    machine.configure({CUSTOMER: True, LEGACY: True} if not hook else {CUSTOMER: True})
    _ships(machine)
    _installed(machine, "0.3.3", hook=hook)
    machine.mask = True
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    assert _UPDATE in machine.calls()
    assert (_UNINSTALL in machine.calls()) is not hook
    assert machine.plugins() == {CUSTOMER: True}
    assert doc["restart_note"]
    status = machine.run("status")[1]
    assert status["status"] == "on", status
    assert "repair" not in status


def test_an_update_that_leaves_the_old_version_is_refused(machine):
    # Amended 2026-12-06 (OMN-26620, customer end-to-end test E2E-2): an update
    # that keeps the old version is followed by the install a fresh setup runs,
    # so the switch ends on with the shipped plugin. The refusal when that
    # install fails too is test_a_plugin_update_that_fails_names_it_and_keeps_
    # the_working_setup in test_delegation_plain_plugin_omn26620.py.
    machine.configure({CUSTOMER: True}, stale_update=True)
    _ships(machine)
    _installed(machine, "0.3.3", hook=True)
    code, doc = machine.run("on")
    assert code == 0, doc
    assert machine.run("status")[1]["status"] == "on"


class _Runner(Backend):
    def __init__(self, env) -> None:
        super().__init__()
        self.env = env

    async def capture(self, argv, stdin=None):
        if argv[:1] == ("delegation",):
            self.calls.append(argv)
            result = _invoke(argv[1:])
            return result.exit_code, result.output, ""
        return await super().capture(argv, stdin)


def _invoke(argv):
    from click.testing import CliRunner

    return CliRunner().invoke(cli.delegation_group, list(argv))


@pytest.mark.parametrize("paused", [False, True])
async def test_opening_the_tui_repairs_once(machine, offline, paused):
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import _delegation_read

    _old_home(machine)
    if paused:
        assert machine.run("on")[0] == 0
        _old_home(machine)
        write_switches(read_switches().model_copy(update={"prompts": False}))
    runner = _Runner(machine)
    made = app(runner)
    fixture_status = made._load_status

    async def read_status():
        result = _invoke(("status", "--json"))
        state, hooks, problem = _delegation_read(result.exit_code, result.output)
        return (await fixture_status()).model_copy(
            update={"delegation": state, "hooks": hooks, "problem": problem}
        )

    made._load_status = read_status
    async with made.run_test(size=(120, 34)) as pilot:
        await start(pilot)
        await settle(pilot, 30)
    wanted = ("delegation", "on", "--json", *(("--no-prompts",) if paused else ()))
    repairs = [call for call in runner.calls if call[:2] == ("delegation", "on")]
    assert repairs == [wanted]
    assert machine.plugins() == {CUSTOMER: True}
    assert read_switches().prompts is not paused


_ONEX = """#!/bin/sh
echo "$ONEX_CLI_SHOW_ALL_COMMANDS $*" >> "{log}"
if [ "$2" = "status" ]; then
  echo '{status}'
else
  echo '{{"status": "on", "restart_note": "restart"}}'
fi
"""


@pytest.mark.parametrize(
    ("status", "runs"),
    [
        (
            {"status": "off", "repair": "needed", "switches": {"prompts": "on"}},
            ["1 delegation status --json", "1 delegation on --json"],
        ),
        (
            {"status": "off", "repair": "needed", "switches": {"prompts": "paused"}},
            ["1 delegation status --json", "1 delegation on --json --no-prompts"],
        ),
        ({"status": "on"}, ["1 delegation status --json"]),
    ],
)
def test_update_runs_the_new_onex_repair(tmp_path: Path, status, runs):
    onex = tmp_path / "env/bin/onex"
    onex.parent.mkdir(parents=True)
    log = tmp_path / "onex.log"
    onex.write_text(_ONEX.format(log=log, status=json.dumps(status)))
    onex.chmod(0o755)
    HandlerOnexUpdate(tool_env=tmp_path / "env").repair_delegation()
    assert log.read_text().splitlines() == runs
