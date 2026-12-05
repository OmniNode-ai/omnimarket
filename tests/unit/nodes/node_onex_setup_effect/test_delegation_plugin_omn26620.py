# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator wants the delegation switch to control the skill and the hook.

AC91-96 regressions include a disabled skill after On, a live skill after Off,
changing a developer plugin, hiding half states, leaving half-applied changes,
and asking for a restart after an unchanged command. The fake Claude program
records every call and keeps its user installation between invocations.
"""

import json
import os

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    register_named_connection,
)
from omnimarket.nodes.node_onex_setup_effect import cli_delegation as cli
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    HandlerSetupClaude,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_observation import (
    ModelSetupObservation,
)
from omnimarket.projection.sqlite_database import default_evidence_db_path
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    offline,
    screen_text,
    settle,
    start,
    text_in,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]
CUSTOMER = "onex@omninode-tools"
DEVELOPER = "onex@omninode-tools-dev"
RESTART = "Restart Claude Code, or run /reload-plugins, to apply this."

_FAKE = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
root = Path(os.environ['CLAUDE_CONFIG_DIR'])
args = sys.argv[1:]
with (root/'calls').open('a') as log:
    print(json.dumps(args), file=log)
state = json.loads((root/'state').read_text())
customer = 'onex@omninode-tools'
if args == ['auth', 'status', '--json']:
    print(json.dumps({'loggedIn': state.get('signed_in',True)}))
elif args == ['plugin', 'list', '--json']:
    if (root/'list-unreadable').exists():
        sys.exit(1)
    print(json.dumps([{'id': key, 'scope':'user', 'enabled': value} for key,value in state['plugins'].items()]))
elif args[:3] == ['plugin','marketplace','add']:
    print('ok')
elif args[:2] == ['plugin','install'] and args[2] == customer:
    state['plugins'][customer] = True
    (root/'plugins/installed_plugins.json').write_text(json.dumps({'version':2,'plugins':{customer:[{'scope':'user','installPath':str(root/'package'),'version':'1'}]}}))
    print('ok')
elif args[:2] in (['plugin','enable'],['plugin','disable']) and args[2:] == [customer,'--scope','user','--json']:
    if state.get('fail') == args[1]:
        print('private vendor diagnostic',file=sys.stderr)
        sys.exit(1)
    state['plugins'][customer] = args[1] == 'enable'
    if state.get('lose_list_after_write'):
        (root/'list-unreadable').touch()
    print(json.dumps({'command':args[1],'outcome':state.get('receipt','ok'),'pluginId':customer,'scope':'user'}))
else:
    sys.exit(2)
(root/'state').write_text(json.dumps(state))
"""


class Environment:
    def __init__(self, root, monkeypatch):
        self.root = root
        self.mask = self.hook = False
        self.fail_hooks = False
        root.mkdir()
        (root / "plugins").mkdir()
        package = root / "package/.claude-plugin"
        package.mkdir(parents=True)
        (package / "plugin.json").write_text(
            json.dumps({"name": "onex", "version": "1"})
        )
        binary = root / "claude"
        binary.write_text(_FAKE)
        binary.chmod(0o755)
        monkeypatch.setenv("HOME", str(root))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(root))
        monkeypatch.setenv("PATH", str(root) + os.pathsep + os.environ["PATH"])
        monkeypatch.delenv("ONEX_HOOKS_MASK", raising=False)
        monkeypatch.setattr(
            HandlerSetupClaude,
            "_customer_marketplace",
            classmethod(lambda _cls: root / "package"),
        )
        monkeypatch.setattr(cli, "delegation_switch_enabled", lambda: self.mask)
        monkeypatch.setattr(cli, "_switch", lambda on: setattr(self, "mask", on))
        monkeypatch.setattr(
            cli,
            "HandlerSetupClaude",
            lambda *, name, replace=False: (
                HandlerSetupClaude(name=name, replace=replace)
                if name == "claude-plugin"
                else self
            ),
        )
        self.configure({})

    def configure(self, plugins, **flags):
        (self.root / "state").write_text(json.dumps({"plugins": plugins, **flags}))
        (self.root / "plugins/installed_plugins.json").write_text(
            json.dumps(
                {
                    "version": 2,
                    "plugins": {
                        k: [
                            {
                                "scope": "user",
                                "installPath": str(self.root / "package"),
                                "version": "1",
                            }
                        ]
                        for k in plugins
                    },
                }
            )
        )

    def plugins(self):
        return json.loads((self.root / "state").read_text())["plugins"]

    def calls(self):
        path = self.root / "calls"
        return (
            [json.loads(line) for line in path.read_text().splitlines()]
            if path.exists()
            else []
        )

    def observe(self, plan):
        return ModelSetupObservation(
            step="claude-hooks",
            status="success" if self.hook and self.mask else "unavailable",
            evidence={"prompt_hook": "installed" if self.hook else "missing"},
        )

    def apply(self, plan):
        if self.fail_hooks:
            raise ValueError("private hook diagnostic")
        self.hook = self.mask = True

    def remove_delegation_hooks(self):
        self.hook = False

    def run(self, cmd):
        result = CliRunner().invoke(cli.delegation_group, [cmd, "--json"])
        assert result.output, repr(result.exception)
        return result.exit_code, json.loads(result.output)


@pytest.fixture
def machine(tmp_path, monkeypatch):
    env = Environment(tmp_path / "home", monkeypatch)
    register_named_connection(
        "sample",
        "local",
        "http://192.0.2.10",
        ("ready-model",),
        None,
        db_path=default_evidence_db_path(),
    )
    return env


@pytest.mark.parametrize("present", [True, False])
def test_on_enables_customer_plugin(machine, present):
    machine.configure({CUSTOMER: False} if present else {})
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    assert machine.plugins() == {CUSTOMER: True}
    assert machine.hook
    assert machine.mask
    assert doc["restart_note"] == RESTART
    assert not machine.run("on")[1].get("restart_note")


def test_off_disables_customer_plugin(machine):
    machine.configure({CUSTOMER: True})
    machine.hook = machine.mask = True
    code, doc = machine.run("off")
    assert code == 0, doc.get("fix")
    assert machine.plugins() == {CUSTOMER: False}
    assert not machine.hook
    assert not machine.mask
    assert [
        "plugin",
        "disable",
        CUSTOMER,
        "--scope",
        "user",
        "--json",
    ] in machine.calls()
    assert doc["restart_note"] == RESTART
    assert not machine.run("off")[1].get("restart_note")


@pytest.mark.parametrize(
    "plugins", [{DEVELOPER: True}, {DEVELOPER: True, CUSTOMER: False}]
)
def test_developer_plugin_never_disabled(machine, plugins):
    machine.configure(plugins)
    for action, hook in [("on", "on"), ("off", "off")]:
        code, doc = machine.run(action)
        assert code == 0, doc.get("fix")
        assert doc["skill"] == "enabled"
        assert doc["automatic_hook"] == hook
        assert doc["status"] == action
    assert machine.plugins() == plugins
    assert all(
        call[:2] in (["auth", "status"], ["plugin", "list"]) for call in machine.calls()
    )


@pytest.mark.parametrize(("enabled", "hook"), [(False, True), (True, False)])
def test_status_reads_plugin_enabled_flag(machine, enabled, hook):
    machine.configure({CUSTOMER: enabled})
    machine.hook = machine.mask = hook
    code, doc = machine.run("status")
    assert code == 0, doc.get("fix")
    assert doc["status"] == "needs_attention"
    assert doc["skill"] == ("enabled" if enabled else "disabled")
    assert doc["automatic_hook"] == ("on" if hook else "off")
    assert "onex delegation on" in doc["fix"]
    assert ["plugin", "list", "--json"] in machine.calls()
    assert not doc.get("restart_note")
    text = CliRunner().invoke(cli.delegation_group, ["status"]).output
    assert "Needs attention" in text
    assert "Automatic hook" in text


def test_enable_failure_leaves_hook_off(machine):
    machine.configure({CUSTOMER: False}, fail="enable")
    code, doc = machine.run("on")
    assert code == 1
    assert "delegate skill" in doc["fix"]
    assert [
        "plugin",
        "enable",
        CUSTOMER,
        "--scope",
        "user",
        "--json",
    ] in machine.calls()
    assert machine.plugins() == {CUSTOMER: False}
    assert not machine.hook
    assert not machine.mask
    assert "private" not in str(doc)


def test_disable_failure_reports_one_fix(machine):
    machine.configure({CUSTOMER: True}, fail="disable")
    machine.hook = machine.mask = True
    code, doc = machine.run("off")
    assert code == 1
    assert doc["fix"].count("again") == 1
    assert "private" not in str(doc)
    assert machine.hook
    assert machine.mask
    assert machine.plugins()[CUSTOMER]


def test_unsuccessful_receipt_after_partial_write_restores_the_skill(machine):
    machine.configure({CUSTOMER: False}, receipt="error")
    code, doc = machine.run("on")
    assert code == 1
    assert doc["fix"]
    assert machine.plugins() == {CUSTOMER: False}
    assert not machine.hook
    assert not machine.mask


@pytest.mark.parametrize(
    ("action", "already_on", "compensate"),
    [("on", False, "disable"), ("off", True, "enable")],
)
def test_lost_plugin_list_after_write_restores_both_parts(
    machine, action, already_on, compensate
):
    machine.configure({CUSTOMER: already_on}, lose_list_after_write=True)
    machine.hook = machine.mask = already_on
    code, doc = machine.run(action)
    assert code == 1
    assert doc["fix"]
    (machine.root / "list-unreadable").unlink()
    _, status = machine.run("status")
    assert status["status"] == ("on" if already_on else "off")
    assert status["automatic_hook"] == ("on" if already_on else "off")
    assert status["skill"] == ("enabled" if already_on else "disabled")
    assert [
        "plugin",
        compensate,
        CUSTOMER,
        "--scope",
        "user",
        "--json",
    ] in machine.calls()


@pytest.mark.parametrize("list_available", [True, False])
def test_signed_out_status_reads_components_independently(machine, list_available):
    machine.configure({CUSTOMER: True}, signed_in=False)
    machine.hook = machine.mask = True
    if not list_available:
        (machine.root / "list-unreadable").touch()
    code, doc = machine.run("status")
    assert code == 0
    assert doc["claude_code"] == "signed_out"
    assert doc["automatic_hook"] == "on"
    assert doc["skill"] == ("enabled" if list_available else "unknown")
    assert doc["status"] == ("on" if list_available else "needs_attention")
    assert "sign in" in doc["fix"].lower()
    assert ["plugin", "list", "--json"] in machine.calls()


def test_mixed_state_without_models_recommends_working_off_command(
    tmp_path, monkeypatch
):
    env = Environment(tmp_path / "empty", monkeypatch)
    env.configure({CUSTOMER: True})
    _, doc = env.run("status")
    assert doc["status"] == "needs_attention"
    assert doc["fix"] == "Run onex delegation off."
    assert env.run("off")[0] == 0
    assert env.run("status")[1]["status"] == "off"


@pytest.mark.parametrize("action", ["on", "off"])
@pytest.mark.parametrize("problem", ["not_installed", "signed_out"])
def test_unavailable_claude_leaves_both_parts_alone(
    machine, action, problem, monkeypatch
):
    machine.configure({CUSTOMER: True}, signed_in=False)
    machine.hook = machine.mask = True
    if problem == "not_installed":
        monkeypatch.setenv("PATH", str(machine.root / "absent"))
    code, doc = machine.run(action)
    assert code == 1
    assert doc["claude_code"] == problem
    assert "try again" in doc["fix"]
    assert machine.hook
    assert machine.mask
    assert machine.plugins()[CUSTOMER]
    assert all(call[:2] == ["auth", "status"] for call in machine.calls())


def test_hook_failure_rolls_back_new_install(machine):
    machine.fail_hooks = True
    code, doc = machine.run("on")
    assert code == 1
    assert machine.plugins() == {CUSTOMER: False}
    assert not machine.mask
    assert not machine.hook
    assert not doc.get("restart_note")


def test_no_saved_model_refuses_before_claude(tmp_path, monkeypatch):
    machine = Environment(tmp_path / "empty", monkeypatch)
    code, doc = machine.run("on")
    assert code == 1
    assert "No model can run tasks yet" in doc["fix"]
    assert machine.calls() == []


PROFILE_REFUSAL = "Delegation belongs to another Claude profile; uninstall that profile before changing it."


@pytest.mark.parametrize(
    ("output", "plain"),
    [
        (PROFILE_REFUSAL, True),
        ("private token " + PROFILE_REFUSAL, False),
        (PROFILE_REFUSAL + " private token", False),
    ],
)
def test_hook_installer_returns_only_a_recognized_refusal(
    machine, monkeypatch, output, plain
):
    from omnimarket.nodes.node_onex_setup_effect.handlers import (
        handler_setup_claude as owner,
    )
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_command_result import (
        ModelSetupCommandResult,
    )

    machine.configure({CUSTOMER: False})
    step = HandlerSetupClaude(name="claude-hooks")
    monkeypatch.setattr(
        step, "_legacy_installer", lambda: machine.root / "installer.sh"
    )
    monkeypatch.setattr(
        owner, "observe_legacy_hooks", lambda *_args: machine.observe(None)
    )
    requests = []

    def fail_installer(request):
        requests.append(request)
        return ModelSetupCommandResult(
            argv=request.argv,
            returncode=1,
            stdout="",
            stderr="private diagnostic\n" + output + "\n",
        )

    monkeypatch.setattr(step._commands, "handle", fail_installer)
    monkeypatch.setattr(machine, "apply", step.apply)
    code, doc = machine.run("on")
    assert code == 1
    assert "private" not in str(doc)
    assert (doc["fix"] == PROFILE_REFUSAL) == plain
    if not plain:
        assert "hook settings" in doc["fix"]
    assert len(requests) == 1
    assert requests[0].timeout_seconds > 10
    assert machine.plugins()[CUSTOMER] is False


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
@pytest.mark.parametrize(
    "scenario", ["customer", "half", "developer", "refusal", "no_models"]
)
async def test_plugin_states_on_delegation(machine, size, scenario, monkeypatch):
    class Runner(Backend):
        async def capture(self, argv, stdin=None):
            if argv[:1] == ("delegation",):
                code, doc = machine.run(argv[1])
                return code, json.dumps(doc), ""
            return await super().capture(argv, stdin)

    half = scenario == "half"
    dev = scenario == "developer"
    machine.configure(
        {DEVELOPER: True} if dev else {CUSTOMER: False}, fail="enable" if half else ""
    )
    if scenario == "refusal":
        from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_setup_step import (
            SetupStepRefusedError,
        )

        def refused(_plan):
            raise SetupStepRefusedError(PROFILE_REFUSAL)

        monkeypatch.setattr(machine, "apply", refused)
    machine.hook = machine.mask = half
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
        ModelTuiSelection,
        _delegation_read,
    )

    if scenario == "no_models":
        machine.configure({CUSTOMER: True})
        monkeypatch.setattr(cli, "_has_runnable_model", lambda: False)
        made = app(Runner(), delegation="off", chosen=ModelTuiSelection)
    else:
        made = app(Runner(), delegation="off")

    fixture_status = made._load_status

    async def read_status():
        code, doc = machine.run("status")
        status, hooks, problem = _delegation_read(code, json.dumps(doc))
        return (await fixture_status()).model_copy(
            update={"delegation": status, "hooks": hooks, "problem": problem}
        )

    messages = []
    monkeypatch.setattr(made, "notify", lambda message, **_kw: messages.append(message))
    made._load_status = read_status
    async with made.run_test(size=size) as pilot:
        await start(pilot)
        await command(pilot, "delegation")

        def words():
            return " ".join(screen_text(made).replace("│", " ").split())

        async def panel_words(selector):
            # At 80x24 the summary scrolls while Recent tasks stays in view.
            panel = made.screen.query_one("#claude-panel")
            widget = panel.query_one(selector)
            if widget.styles.dock != "bottom":
                panel.scroll_to_widget(widget, animate=False, top=True)
                await pilot.pause()
            return " ".join(text_in(made, widget).split())

        off = "onex plugin off · /onex:delegate not available"
        on = "onex plugin on · /onex:delegate ready"
        developer = "onex plugin developer plugin, always on"
        if scenario == "no_models":
            assert "Needs attention" in await panel_words("#dsays-head")
            assert "Turn delegation off to repair it." in await panel_words(
                "#claude-off"
            )
            assert "space turn off" in words()
            await pilot.press("space")
            await settle(pilot, 18)
            assert off in await panel_words("#deleg-components")
            assert "Automatic hook off" in await panel_words("#deleg-components")
            assert machine.plugins() == {CUSTOMER: False}
            return
        assert (developer if dev else off) in await panel_words("#deleg-components")
        if half:
            assert "Automatic hook on" in await panel_words("#deleg-components")
            assert "Needs attention" in await panel_words("#dsays-head")
            await pilot.press("space")
            await settle(pilot, 18)
            assert "try again" in (await panel_words("#dnote")).lower()
            assert not machine.hook
            return
        assert "Automatic hook off" in await panel_words("#deleg-components")
        assert "Claude Code does every task itself." in await panel_words("#claude-off")
        await pilot.press("space")
        await settle(pilot, 18)
        if scenario == "refusal":
            assert PROFILE_REFUSAL in await panel_words("#dnote")
            assert not machine.plugins()[CUSTOMER]
            return
        assert (developer if dev else on) in await panel_words("#deleg-components")
        assert "Automatic hook on" in await panel_words("#deleg-components")
        assert "Small, clear tasks go to your models." in await panel_words(
            "#claude-off"
        )
        assert "Planning and review stay in Claude." in await panel_words(
            "#hooks-title"
        )
        assert RESTART in await panel_words("#dnote")
        if not dev:
            assert (
                "✓ Delegation is on: the onex plugin is enabled in Claude Code."
                in messages
            )
        await pilot.press("space")
        await settle(pilot, 18)
        assert (developer if dev else off) in await panel_words("#deleg-components")
        assert "Automatic hook off" in await panel_words("#deleg-components")
        if not dev:
            assert (
                "✓ Delegation is off: the onex plugin is disabled in Claude Code."
                in messages
            )
        else:
            assert all("plugin is disabled" not in message for message in messages)
