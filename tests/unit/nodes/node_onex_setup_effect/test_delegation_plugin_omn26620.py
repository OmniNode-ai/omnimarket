# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The operator switches one onex plugin on and off (AC99-103).

Cover the vendor calls, a missing install, the developer guard, legacy
migration without losing history, rollback, and the exact CLI and page text.
The fake Claude program records every call and persists its user registry.
"""

import hashlib
import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from omnimarket.nodes.node_hook_delegate_effect.cli_claude_hook import (
    delegation_hook_command,
)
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
LEGACY = "onex-delegation@onex-delegation-local"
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
def record():
    # Real Claude Code keeps enabled plugins and the account in these files.
    path = root/'settings.json'
    try:
        settings = json.loads(path.read_text()) if path.exists() else {}
    except ValueError:
        return
    settings['enabledPlugins'] = state['plugins']
    path.write_text(json.dumps(settings))
customer = 'onex@omninode-tools'
if args == ['auth', 'status', '--json']:
    print(json.dumps({'loggedIn': state.get('signed_in',True)}))
elif args == ['plugin', 'list', '--json']:
    if (root/'list-unreadable').exists():
        sys.exit(1)
    print(json.dumps([{'id': key, 'scope':'user', 'enabled': value} for key,value in state['plugins'].items()]))
elif args[:3] == ['plugin','marketplace','add']:
    print('ok')
elif args == ['plugin', 'update', customer, '--scope', 'user']:
    if not state.get('stale_update'):
        registry = root/'plugins/installed_plugins.json'
        data = json.loads(registry.read_text())
        data['plugins'][customer][0].update(installPath=str(root/'package'), version='1')
        registry.write_text(json.dumps(data))
    print('ok')
elif args[:2] == ['plugin','install'] and args[2] == customer:
    state['plugins'][customer] = True
    registry = root/'plugins/installed_plugins.json'
    data = json.loads(registry.read_text())
    data['plugins'][customer] = [{'scope':'user','installPath':str(root/'package'),'version':'1'}]
    registry.write_text(json.dumps(data))
    print('ok')
elif args == ['plugin','uninstall',customer,'--scope','user','--keep-data']:
    del state['plugins'][customer]
    registry = root/'plugins/installed_plugins.json'
    data = json.loads(registry.read_text())
    del data['plugins'][customer]
    registry.write_text(json.dumps(data))
elif args == ['plugin','install','onex-delegation@onex-delegation-local','--scope','user']:
    state['plugins'][args[2]] = True
    registry = root/'plugins/installed_plugins.json'
    data = json.loads(registry.read_text())
    data['plugins'][args[2]] = [{'scope':'user','installPath':str(root/'package'),'version':'1'}]
    registry.write_text(json.dumps(data))
elif args == ['plugin','disable','onex-delegation@onex-delegation-local','--scope','user']:
    state['plugins'][args[2]] = False
elif args == ['plugin','uninstall','onex-delegation@onex-delegation-local','--scope','user','--keep-data']:
    del state['plugins'][args[2]]
    registry = root/'plugins/installed_plugins.json'
    data = json.loads(registry.read_text())
    del data['plugins'][args[2]]
    registry.write_text(json.dumps(data))
    if state.get('partial_uninstall'):
        (root/'state').write_text(json.dumps(state))
        record()
        sys.exit(1)
    print('ok')
elif args[:2] in (['plugin','enable'],['plugin','disable']) and args[2:] == [customer,'--scope','user','--json']:
    if state['plugins'].get(customer) is (args[1] == 'enable'):
        print(json.dumps({'command':args[1],'outcome':'failed','plugin':customer,'scope':'user','alreadyInGoalState':True,'failureCode':'already_in_goal_state'}))
        sys.exit(1)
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
if args[:1] == ['plugin'] and args[1] != 'list':
    record()
"""


class Environment:
    def __init__(self, root, monkeypatch):
        self.root = root
        self.mask = self.hook = False
        self.fail_hooks = False
        self.legacy_steps = []
        root.mkdir()
        (root / "plugins").mkdir()
        package = root / "package/.claude-plugin"
        package.mkdir(parents=True)
        (package / "plugin.json").write_text(
            json.dumps({"name": "onex", "version": "1"})
        )
        hooks = root / "package/hooks/hooks.json"
        hooks.parent.mkdir()
        # OMN-26620 option A: the plugin runs the installed onex, with no script.
        prompt = {
            "type": "command",
            "command": "out=$(ONEX_CLI_SHOW_ALL_COMMANDS=1 onex delegation-hook"
            " 2>/dev/null) && printf '%s' \"$out\" || true",
        }
        hooks.write_text(
            json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [prompt]}]}})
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
        monkeypatch.setattr(cli, "saved_delegation_switch_enabled", lambda: self.mask)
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
        # As the stand-in claude does: merged, and a broken file is left alone.
        path = self.root / "settings.json"
        try:
            settings = json.loads(path.read_text()) if path.exists() else {}
            path.write_text(json.dumps({**settings, "enabledPlugins": plugins}))
        except ValueError:
            pass
        signed_in = flags.get("signed_in", True)
        (self.root / ".claude.json").write_text(
            json.dumps({"oauthAccount": {"accountUuid": "test"}} if signed_in else {})
        )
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
        self.legacy_steps.append("observe")
        return ModelSetupObservation(
            step="claude-hooks",
            status="success" if self.hook and self.mask else "unavailable",
            evidence={"prompt_hook": "installed" if self.hook else "missing"},
        )

    def apply(self, plan):
        self.legacy_steps.append("apply")
        if self.fail_hooks:
            raise ValueError("private hook diagnostic")
        self.hook = self.mask = True

    def remove_delegation_hooks(self, *, developer_hooks=False):
        self.legacy_steps.append(
            "developer uninstall" if developer_hooks else "uninstall"
        )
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
    mutations = [
        argv
        for argv in machine.calls()
        if argv[:2] not in (["plugin", "list"], ["auth", "status"])
    ]
    install = (
        []
        if present
        else [
            ["plugin", "marketplace", "add", str(machine.root / "package")],
            ["plugin", "install", CUSTOMER],
        ]
    )
    assert mutations == [
        *install,
        ["plugin", "enable", CUSTOMER, "--scope", "user", "--json"],
    ]
    assert machine.legacy_steps == []
    assert machine.mask
    assert doc["restart_note"] == RESTART
    assert not machine.run("on")[1].get("restart_note")


def test_off_disables_customer_plugin(machine):
    machine.configure({CUSTOMER: True})
    machine.hook = machine.mask = True
    code, doc = machine.run("off")
    assert code == 0, doc.get("fix")
    assert machine.plugins() == {CUSTOMER: False}
    assert machine.legacy_steps == []
    assert not machine.mask
    mutations = [
        argv
        for argv in machine.calls()
        if argv[:2] not in (["plugin", "list"], ["auth", "status"])
    ]
    assert mutations == [["plugin", "disable", CUSTOMER, "--scope", "user", "--json"]]
    assert doc["restart_note"] == RESTART
    assert not machine.run("off")[1].get("restart_note")


@pytest.mark.parametrize(
    "plugins", [{DEVELOPER: True}, {DEVELOPER: True, CUSTOMER: False}]
)
def test_developer_plugin_never_disabled(machine, plugins):
    machine.configure(plugins)
    for action in ("on", "off"):
        code, doc = machine.run(action)
        assert code == 0, doc.get("fix")
        assert doc["skill"] == "enabled"
        assert machine.mask is (action == "on")
        assert machine.hook is (action == "on")
        assert doc["status"] == action
    assert machine.legacy_steps.count("apply") == 1
    assert machine.legacy_steps.count("developer uninstall") == 1
    assert machine.plugins() == plugins
    assert all(
        call[:2] in (["auth", "status"], ["plugin", "list"]) for call in machine.calls()
    )


def test_developer_installer_argv(tmp_path, monkeypatch):
    from tests.unit.nodes.node_onex_setup_effect.test_setup_legacy_hooks import bundle

    owner, plan, _installed, _profile, installer, commands = bundle(
        tmp_path, monkeypatch
    )
    assert owner.apply(plan.model_copy(update={"developer": True})) is None
    assert len(commands) == 1
    argv = commands[0]
    assert argv[:2] == ("/bin/bash", str(installer))
    assert "--apply" in argv
    assert "--developer-hooks" in argv
    owner.remove_delegation_hooks(developer_hooks=True)
    assert "--uninstall" in commands[-1]
    assert "--developer-hooks" in commands[-1]


def test_developer_guard_without_hook_can_install_it(machine):
    machine.configure({DEVELOPER: True})
    machine.mask = True
    assert machine.run("status")[1]["status"] == "off"
    assert machine.run("on")[0] == 0
    assert machine.hook
    assert machine.run("status")[1]["status"] == "on"


def test_refused_developer_hook_keeps_profile_and_guard(machine):
    machine.configure({DEVELOPER: True})
    machine.fail_hooks = True
    code, doc = machine.run("on")
    assert code == 1
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert "onex could not turn on the onex plugin in Claude Code." in doc["fix"], doc
    assert "private" not in str(doc)
    assert not machine.mask
    assert machine.plugins() == {DEVELOPER: True}


@pytest.mark.parametrize(("enabled", "hook"), [(False, True), (True, False)])
def test_status_reads_plugin_enabled_flag(machine, enabled, hook):
    machine.configure({CUSTOMER: enabled})
    machine.hook = machine.mask = hook
    code, doc = machine.run("status")
    assert code == 0, doc.get("fix")
    state = "on" if enabled else "off"
    assert doc["status"] == state
    assert doc["skill"] == ("enabled" if enabled else "disabled")
    assert machine.calls() == []  # AC58: running claude writes to the home
    assert not doc.get("restart_note")
    assert (
        CliRunner().invoke(cli.delegation_group, ["status"]).output
        == f"onex plugin  {state}\n"
    )


@pytest.mark.parametrize("action", ["on", "off"])
def test_legacy_plugin_and_rows_are_removed_once(machine, action):
    machine.configure({CUSTOMER: action == "off", LEGACY: True})
    root = machine.root / ".omninode/delegation"
    root.mkdir(parents=True)
    history = root / "history.sqlite"
    history.write_bytes(b"retained run history")
    prefix = root / "plugin/plugins/onex/hooks"
    prompt = {
        "type": "command",
        "command": f"ONEX_DELEGATION_HOOK=prompts {prefix}/scripts/pre_tool_use_delegation.sh",
    }
    helper = {
        "type": "command",
        "command": f"{prefix}/lib/delegation_hook_runner.py --history-only",
    }
    other = {
        "type": "command",
        "command": "/somewhere/else/hooks/scripts/pre_tool_use_delegation.sh",
    }
    settings = machine.root / "settings.json"
    reader = {
        "type": "command",
        "command": f"cat {prefix}/scripts/pre_tool_use_delegation.sh",
    }
    keep = {
        "hooks": {"UserPromptSubmit": [{"matcher": "*", "hooks": [other, reader]}]},
        "theme": "dark",
    }
    before = json.loads(json.dumps(keep))
    groups = before["hooks"]["UserPromptSubmit"]
    groups[0]["hooks"].insert(0, prompt)
    groups.append({"hooks": [helper]})
    settings.write_text(json.dumps(before))
    assert machine.run(action)[0] == 0
    assert machine.plugins() == {CUSTOMER: action == "on"}
    kept = json.loads(settings.read_text())
    kept.pop("enabledPlugins")  # Claude Code's own record of the switch
    assert kept == keep
    stamp = settings.stat().st_mtime_ns
    assert machine.run(action)[0] == 0
    assert (
        machine.calls().count(
            ["plugin", "uninstall", LEGACY, "--scope", "user", "--keep-data"]
        )
        == 1
    )
    assert settings.stat().st_mtime_ns == stamp
    assert history.read_bytes() == b"retained run history"


_HOOK_LINE = (
    "out=$(ONEX_CLI_SHOW_ALL_COMMANDS=1 onex delegation-hook"
    " 2>/dev/null) && printf '%s' \"$out\" || true"
)


@pytest.mark.parametrize(
    "command",
    [
        "echo 'onex delegation-hook'",
        "# " + _HOOK_LINE,
        "true || " + _HOOK_LINE,
        "onex delegation-hook",
    ],
    ids=["printed", "commented-out", "never-reached", "unguarded"],
)
def test_a_line_that_only_mentions_the_hook_keeps_the_old_plugin(machine, command):
    """OMN-26620: only the exact interface line replaces the old plugin."""
    hooks = machine.root / "package/hooks/hooks.json"
    row = {"type": "command", "command": command}
    hooks.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [row]}]}}))
    machine.configure({CUSTOMER: True, LEGACY: True})
    code, doc = machine.run("on")
    uninstall = ["plugin", "uninstall", LEGACY, "--scope", "user", "--keep-data"]
    assert uninstall not in machine.calls()
    assert LEGACY in machine.plugins()
    assert code == 1, doc


def _skill_only_install(machine, **flags):
    machine.configure({CUSTOMER: True, LEGACY: True}, **flags)
    old = machine.root / "old-cache/0.3.3"
    (old / ".claude-plugin").mkdir(parents=True)
    (old / ".claude-plugin/plugin.json").write_text('{"name":"onex","version":"0.3.3"}')
    skill = old / "skills/delegate/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("Delegate a task")
    registry = machine.root / "plugins/installed_plugins.json"
    data = json.loads(registry.read_text())
    data["plugins"][CUSTOMER][0].update(installPath=str(old), version="0.3.3")
    registry.write_text(json.dumps(data))
    machine.mask = True


@pytest.mark.parametrize("stale", [False, True])
def test_skill_only_install_must_gain_hook_before_migration(machine, stale):
    _skill_only_install(machine, stale_update=stale)
    code, doc = machine.run("on")
    update = ["plugin", "update", CUSTOMER, "--scope", "user"]
    uninstall = ["plugin", "uninstall", LEGACY, "--scope", "user", "--keep-data"]
    assert update in machine.calls()
    # Amended 2026-12-06 (OMN-26620, customer end-to-end test E2E-2): a
    # `plugin update` that keeps the old copy (stale) is followed by the
    # install a fresh setup runs, so a current onex finishes the switch
    # either way; the old plugin still goes only after the new one has its hook.
    assert code == 0, doc
    assert doc["restart_note"]
    assert machine.calls().index(update) < machine.calls().index(uninstall)
    assert machine.plugins() == {CUSTOMER: True}
    assert machine.run("on")[0] == 0
    assert machine.calls().count(update) == 1
    assert machine.mask


def test_upgrade_failure_restores_the_working_customer_version(machine, monkeypatch):
    _skill_only_install(machine)
    registry = machine.root / "plugins/installed_plugins.json"
    before = json.loads(registry.read_text())

    def refuse(_on):
        raise OSError("read-only")

    monkeypatch.setattr(cli, "_switch", refuse)
    code, doc = machine.run("on")
    assert code == 1
    assert doc["fix"]
    assert json.loads(registry.read_text()) == before
    assert machine.plugins() == {CUSTOMER: True, LEGACY: True}
    assert machine.mask


@pytest.mark.parametrize("failure", ["disable", "switch", "settings"])
def test_failed_off_keeps_the_working_legacy_hook(machine, monkeypatch, failure):
    _skill_only_install(machine, fail=failure)
    if failure == "switch":

        def refuse(_on):
            raise OSError("read-only")

        monkeypatch.setattr(cli, "_switch", refuse)
    if failure == "settings":
        (machine.root / "settings.json").write_text("invalid")
    code, doc = machine.run("off")
    assert code == 1
    assert doc["fix"]
    assert machine.plugins() == {CUSTOMER: True, LEGACY: True}
    assert [
        "plugin",
        "uninstall",
        LEGACY,
        "--scope",
        "user",
        "--keep-data",
    ] not in machine.calls()
    assert machine.mask


@pytest.mark.parametrize("enabled", [False, True])
def test_failed_uninstall_restores_legacy_plugin_and_guard(machine, enabled):
    machine.configure({CUSTOMER: True, LEGACY: enabled}, partial_uninstall=True)
    machine.mask = True
    code, doc = machine.run("off")
    assert code == 1
    assert doc["fix"]
    assert machine.plugins() == {CUSTOMER: True, LEGACY: enabled}
    assert machine.mask


def test_off_preserves_operator_stop_hook_in_old_directory(machine):
    machine.configure({CUSTOMER: False})
    root = machine.root / ".omninode/delegation"
    hook = {"type": "command", "command": str(root / "hook-scripts/notify-on-stop.sh")}
    settings = machine.root / "settings.json"
    original = json.dumps({"theme": "dark", "hooks": {"Stop": [{"hooks": [hook]}]}})
    settings.write_text(original)
    assert machine.run("off")[0] == 0
    assert settings.read_text() == original


def test_migration_distinguishes_legacy_command_arguments_and_events(machine):
    machine.configure({CUSTOMER: False})
    root = machine.root / ".omninode/delegation"
    installed = root / "plugin/plugins/onex/hooks"
    prompt = installed / "scripts/pre_tool_use_delegation.sh"
    history = installed / "lib/delegation_hook_runner.py"

    def row(cmd):
        return {"type": "command", "command": cmd}

    original = {
        "theme": "dark",
        "hooks": {
            "UserPromptSubmit": [
                {
                    "hooks": [
                        row(f"{prompt} --personal"),
                        row(f"{history} --personal"),
                        row(f"{prompt} && /bin/true"),
                        row(f"python {prompt}"),
                    ]
                }
            ],
            "Stop": [{"hooks": [row(str(prompt))]}],
        },
    }
    before = json.loads(json.dumps(original))
    before["hooks"]["UserPromptSubmit"][0]["hooks"].extend(
        [
            row(
                f"PLUGIN_PYTHON_BIN=/venv/bin/python ONEX_DELEGATION_HOOK=prompts bash '{prompt}'"
            ),
            row(
                f"PLUGIN_PYTHON_BIN=/venv/bin/python /venv/bin/python '{history}' --history-only 2>/dev/null || true"
            ),
            row(str(root / "hook-scripts/user_prompt_delegation_classifier.sh")),
        ]
    )
    before["hooks"]["PostToolUse"] = [
        {"hooks": [row(str(installed / "scripts/post_tool_use_cost_accounting.sh"))]}
    ]
    before["hooks"]["SessionStart"] = [
        {"hooks": [row(str(installed / "scripts/session-start.sh"))]}
    ]
    before["hooks"]["SessionEnd"] = [
        {"hooks": [row(str(installed / "scripts/session-end.sh"))]}
    ]
    before["hooks"]["PreToolUse"] = [
        {
            "matcher": "Agent|Task",
            "hooks": [row(f"ONEX_DELEGATION_HOOK=subagents {prompt}")],
        }
    ]
    settings = machine.root / "settings.json"
    settings.write_text(json.dumps(before))
    assert machine.run("off")[0] == 0
    assert json.loads(settings.read_text()) == original


def test_enable_failure_leaves_hook_off(machine):
    machine.configure({CUSTOMER: False}, fail="enable")
    code, doc = machine.run("on")
    assert code == 1
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert "onex could not turn on the onex plugin in Claude Code." in doc["fix"], doc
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
    assert machine.mask is already_on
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
        (machine.root / "settings.json").write_text('{"enabledPlugins": []}')
    code, doc = machine.run("status")
    assert code == 0
    assert doc["claude_code"] == "signed_out"
    assert machine.mask
    assert doc["skill"] == ("enabled" if list_available else "unknown")
    assert doc["status"] == ("on" if list_available else "unknown")
    assert "sign in" in doc["fix"].lower()
    assert machine.calls() == []


def test_enabled_plugin_without_models_can_still_be_turned_off(tmp_path, monkeypatch):
    env = Environment(tmp_path / "empty", monkeypatch)
    env.configure({CUSTOMER: True})
    _, doc = env.run("status")
    assert doc["status"] == "on"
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


@pytest.mark.parametrize("plugins", [{}, {LEGACY: True}])
def test_guard_failure_rolls_back_new_install(machine, monkeypatch, plugins):
    machine.configure(plugins)

    def fail_guard(_on):
        raise RuntimeError("private diagnostic")

    monkeypatch.setattr(cli, "_switch", fail_guard)
    code, doc = machine.run("on")
    assert code == 1
    # AC102 restores the original registration set when the switch fails.
    assert machine.plugins() == plugins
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
    # AC99 retires this installer from delegation; the explicit setup step still owns it.
    with pytest.raises((RuntimeError, ValueError)) as caught:
        step.apply(cli._plan())
    assert "private" not in str(caught.value)
    assert (str(caught.value) == PROFILE_REFUSAL) == plain
    assert len(requests) == 1
    assert requests[0].timeout_seconds > 10
    assert machine.plugins()[CUSTOMER] is False


@pytest.mark.parametrize("size", [(120, 34), (80, 24)])
@pytest.mark.parametrize("scenario", ["customer", "half", "developer", "no_models"])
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

        async def panel_words():
            # In a short window the words beside the switch scroll while the note
            # and the links stay in view: read each one scrolled into view.
            panel = made.screen.query_one("#claude-panel")

            def painted(widget):
                return " ".join(text_in(made, widget).replace("│", " ").split())

            said = [painted(panel)]
            for box in panel.query("#dsays > *"):
                if box.display:
                    panel.scroll_to_widget(box, animate=False, top=True)
                    await pilot.pause()
                    said.append(painted(box))
            for says in panel.query("#dsays"):
                says.scroll_home(animate=False)
            await pilot.pause()
            # A capped note: read the rest with Page Down, as a user does.
            if made.screen.query_one("#dnote").display:
                for _ in range(3):
                    await pilot.press("pagedown")
                    await pilot.pause()
                    said.append(painted(panel))
                for box in panel.query("#dsays, #dnote-box"):
                    box.scroll_home(animate=False)
                await pilot.pause()
            return " ".join(said)

        def plugin_line():
            line = made.screen.query_one("#deleg-components")
            return str(line.render()) if line.display else ""

        # Amended 2026-12-06 (OMN-26620, operator report 2026-12-06: Delegation off beside plugin enabled): a developer's line names the automatic hook, and a customer's plugin line, which only repeated the switch, is not shown.
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words): one set of
        # words for a developer and a customer, and no plugin line beside them.
        on = off = ""
        on_words = (
            "Delegation is on",
            "Claude Code sends tasks to your models through the onex plugin.",
        )
        tip = (
            "Claude Code does the work itself. Turn it on to send tasks to your models."
        )
        gone = (
            "Small, clear tasks go to your models.",
            "Claude Code does every task itself.",
            "Planning and review stay in Claude.",
            "Turn it on to save on small tasks.",
            "onex plugin  o",
        )
        # Amended 2026-12-06 (OMN-26620, operator report 2026-12-06: Delegation off beside plugin enabled): only a developer's line names the automatic hook.
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
        assert "Automatic hook" not in words()
        assert "Needs attention" not in words()
        assert "Mixed" not in words()
        if scenario == "no_models":
            assert plugin_line() == on
            assert "space turn off" in words()
            await pilot.press("space")
            await settle(pilot, 18)
            assert plugin_line() == off
            assert machine.plugins() == {CUSTOMER: False}
            return
        # Amended 2026-12-06 (OMN-26620, operator report 2026-12-06: Delegation off beside plugin enabled): with the switch off a developer's line says the hook is off.
        assert plugin_line() == off
        said = await panel_words()
        assert "Delegation is off" in said, said
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words): the off line is
        # the same for a developer and a customer.
        assert plugin_line() in said, said
        assert tip in said, said
        assert not [line for line in gone if line in said], said
        await pilot.press("space")
        await settle(pilot, 18)
        if half:
            assert "try again" in (await panel_words()).lower()
            assert plugin_line() == off
            return
        assert plugin_line() == on
        said = await panel_words()
        assert all(line in said for line in on_words), said
        assert tip not in said, said
        assert not [line for line in gone if line in said], said
        assert RESTART in await panel_words()
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words): the toast is short
        # and the same for both.
        assert "✓ Delegation is on" in messages, messages
        await pilot.press("space")
        await settle(pilot, 18)
        # Amended 2026-12-06 (OMN-26620, operator report 2026-12-06: Delegation off beside plugin enabled): with the switch off a developer's line says the hook is off.
        assert plugin_line() == off
        assert "✓ Delegation is off" in messages, messages
        said = await panel_words()
        assert "Delegation is off" in said, said
        assert plugin_line() in said, said
        assert tip in said, said
        assert not [line for line in gone if line in said], said


async def test_a_developers_off_switch_is_not_beside_plugin_enabled(
    machine, monkeypatch
):
    """Operator report 2026-12-06: with the switch off and the developer plugin
    on, the Delegation page said "Delegation is off" beside "onex plugin
    enabled". The switch is the automatic hook: its line says the hook is off
    and the plugin stays on."""

    class Runner(Backend):
        async def capture(self, argv, stdin=None):
            if argv[:1] == ("delegation",):
                code, doc = machine.run(argv[1])
                return code, json.dumps(doc), ""
            return await super().capture(argv, stdin)

    from omnimarket.nodes.node_onex_setup_effect.cli_tui import _delegation_read

    machine.configure({DEVELOPER: True})
    machine.hook = machine.mask = False
    made = app(Runner(), delegation="off")
    fixture_status = made._load_status

    async def read_status():
        code, doc = machine.run("status")
        status, hooks, problem = _delegation_read(code, json.dumps(doc))
        return (await fixture_status()).model_copy(
            update={"delegation": status, "hooks": hooks, "problem": problem}
        )

    made._load_status = read_status
    async with made.run_test(size=(140, 40)) as pilot:
        await start(pilot)
        await command(pilot, "delegation")
        assert made.screen._claude_look()[0] is False
        line = made.screen.query_one("#deleg-components")
        # Amended 2026-12-06 (OMN-26620, operator: plain plugin words): no plugin line
        # beside the switch; the words beside it say the state.
        assert not line.display
        shown = " ".join(screen_text(made).replace("│", " ").split())
        assert "Delegation is off" in shown, shown
        assert "onex plugin enabled" not in shown, shown


# OMN-26620 AC102: the old shell hook kept unseen exchanges where onex-paths.sh
# put its state; `onex delegation-hook` reads ONEX_STATE_DIR, else ~/.onex_state.
_SESSION_ID = "554aaf99-session"
_SESSION_FILE = (
    f"claude_prompt_history/{hashlib.sha256(_SESSION_ID.encode()).hexdigest()}.json"
)


def _exchanges(*ids: str) -> list[dict[str, str]]:
    return [
        {"run_id": i, "model": "m", "prompt": f"p-{i}", "answer": f"old-answer-{i}"}
        for i in ids
    ]


def _pending(folder: Path, text: str) -> Path:
    path = folder / _SESSION_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def state_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    for name in ("ONEX_STATE_DIR", "XDG_STATE_HOME", "OMNI" + "_HOME"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _hook_says(machine) -> str:
    """The context `onex delegation-hook` hands Claude for the next prompt."""
    event = {
        "hook_event_name": "UserPromptSubmit",
        "session_id": _SESSION_ID,
        "prompt": "yes",
    }
    done = CliRunner().invoke(delegation_hook_command, input=json.dumps(event))
    assert done.exit_code == 0, done.output
    return done.stdout


@pytest.mark.parametrize("where", ["default", "xdg", "workspace"])
def test_on_hands_the_old_hooks_exchange_to_the_new_hook_once(
    machine, state_env, tmp_path, where
):
    state_env.chdir(tmp_path)
    folder = machine.root / ".local/state/omniclaude"
    if where == "xdg":
        state_env.setenv("XDG_STATE_HOME", str(tmp_path / "x"))
        folder = tmp_path / "x/omniclaude"
    if where == "workspace":
        state_env.setenv("OMNI" + "_HOME", str(tmp_path / "w"))
        folder = tmp_path / "w/.onex_state"
    old = _pending(folder, json.dumps(_exchanges("1")))
    machine.configure({CUSTOMER: False, LEGACY: True})
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    assert not old.exists()
    assert "old-answer-1" in _hook_says(machine)
    assert "old-answer-1" not in _hook_says(machine)
    assert machine.run("on")[0] == 0
    assert "old-answer-1" not in _hook_says(machine)


def test_an_exchange_left_by_an_earlier_off_moves_on_the_next_on(machine, state_env):
    old = _pending(
        machine.root / ".local/state/omniclaude", json.dumps(_exchanges("1"))
    )
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("off")[0] == 0
    assert old.exists()  # switching off moves nothing
    assert not (machine.root / ".onex_state" / _SESSION_FILE).exists()
    assert machine.run("on")[0] == 0
    assert not old.exists()
    new = machine.root / ".onex_state" / _SESSION_FILE
    assert json.loads(new.read_text()) == _exchanges("1")


def test_moving_keeps_what_the_new_folder_holds(machine, state_env, tmp_path):
    state_env.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    old = _pending(
        machine.root / ".local/state/omniclaude", json.dumps(_exchanges("1", "2"))
    )
    new = _pending(tmp_path / "state", json.dumps(_exchanges("2", "3")))
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("on")[0] == 0
    assert json.loads(new.read_text()) == _exchanges("1", "2", "3")
    assert not old.exists()


@pytest.mark.parametrize("broken", ["old", "new"])
def test_an_unreadable_history_is_left_as_it_is(machine, state_env, broken):
    good = json.dumps(_exchanges("1"))
    old = _pending(
        machine.root / ".local/state/omniclaude", "{" if broken == "old" else good
    )
    new = _pending(machine.root / ".onex_state", "{" if broken == "new" else good)
    before = (old.read_text(), new.read_text())
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("on")[0] == 0
    assert (old.read_text(), new.read_text()) == before


def test_a_history_that_cannot_move_never_fails_the_switch(machine, state_env):
    _pending(machine.root / ".local/state/omniclaude", json.dumps(_exchanges("1")))
    (machine.root / ".onex_state").write_text("a file where the folder goes")
    machine.configure({CUSTOMER: True, LEGACY: True})
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    assert machine.plugins() == {CUSTOMER: True}


def test_a_refused_migration_leaves_the_old_exchanges(machine, state_env):
    old = _pending(
        machine.root / ".local/state/omniclaude", json.dumps(_exchanges("1"))
    )
    (machine.root / "settings.json").write_text("{")
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("on")[0] == 1
    assert old.exists()


def test_old_entries_without_a_run_id_are_never_dropped(machine, state_env):
    older = [{"prompt": "p-old", "answer": "a-old"}]
    newer = [{"prompt": "p-new", "answer": "a-new"}]
    _pending(machine.root / ".local/state/omniclaude", json.dumps(older))
    new = _pending(machine.root / ".onex_state", json.dumps(newer))
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("on")[0] == 0
    assert json.loads(new.read_text()) == older + newer


def test_an_empty_state_dir_means_the_default_for_move_and_hook(
    machine, state_env, tmp_path
):
    state_env.setenv("ONEX_STATE_DIR", "")
    state_env.chdir(tmp_path)
    _pending(machine.root / ".local/state/omniclaude", json.dumps(_exchanges("1")))
    machine.configure({CUSTOMER: True, LEGACY: True})
    assert machine.run("on")[0] == 0
    assert (machine.root / ".onex_state" / _SESSION_FILE).exists()
    assert "old-answer-1" in _hook_says(machine)
    assert not (tmp_path / "claude_prompt_history").exists()
    assert not (machine.root / "claude_prompt_history").exists()
    assert not (machine.root / "claude_hook_turns").exists()


def test_a_new_entry_whose_run_id_is_a_list_keeps_both(machine, state_env):
    older = [{"run_id": "1", "answer": "a-old"}]
    newer = [{"run_id": ["x"], "answer": "a-new"}]
    old = _pending(machine.root / ".local/state/omniclaude", json.dumps(older))
    new = _pending(machine.root / ".onex_state", json.dumps(newer))
    machine.configure({CUSTOMER: True, LEGACY: True})
    code, doc = machine.run("on")
    assert code == 0, doc.get("fix")
    assert json.loads(new.read_text()) == older + newer
    assert not old.exists()
