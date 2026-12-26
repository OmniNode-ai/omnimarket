# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex uninstall`` (OMN-25070 AC34, spec amendment 6, 2026-12-08).

The command runs against a uv tool environment on disk, a stand-in ``uv`` and a
stand-in ``onex`` that write every call to one ordered log, a Claude Code
settings file, and the record the installer leaves in ~/.onex.

Failure modes each test catches (the amendment's list, items 9 to 11): an onex,
uv, Python or PATH line it did not install removed; Claude Code delegation left
on so every prompt fails after onex is gone; steps out of order (delegation
off, then the dashboard, then onex and uv, then the PATH line); settings or
login removed without --all, or kept with it; --dry-run removing anything or
listing something other than what would go; the question skipped, or asked
twice; an install made before the record existed losing its uv.

Amended 2026-12-25 (OMN-26620 AC235): the installer can add Tab for onex's commands. Left
behind, every new terminal would read it for a command that is gone.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner, Result

from omnimarket.nodes.node_onex_uninstall_effect import cli as uninstall_cli
from omnimarket.nodes.node_onex_uninstall_effect.handlers.handler_onex_uninstall import (
    HandlerOnexUninstall,
)

pytestmark = pytest.mark.unit

VERSION = "0.0.4"
SETTINGS = {"config.yaml": b"theme: dark\n", "credentials.json": b'{"x": 1}\n'}
START = "# >>> onex installer >>>"
END = "# <<< onex installer <<<"
TAB_START = "# >>> onex completion >>>"
TAB_END = "# <<< onex completion <<<"
OWN = '# my own\nexport PATH="$HOME/.local/bin:$PATH"\nexport FOO=1\n'

_FAKE_UV = """#!{python}
import pathlib, shutil, sys
state = pathlib.Path({state!r})
with (state / "events").open("a") as log:
    log.write("uv " + " ".join(sys.argv[1:]) + "\\n")
if sys.argv[1:] == ["--version"]:
    print("uv 0.13.8 (stand-in)")
elif sys.argv[1:3] == ["tool", "uninstall"]:
    shutil.rmtree({env!r})
    pathlib.Path({launcher!r}).unlink()
"""

# A Python script like the stand-in uv: the tests give PATH an empty folder, so
# a shell script could not find sed or rm.
_FAKE_ONEX = """#!{python}
import json, pathlib, sys
state = pathlib.Path({state!r})
said = " ".join(sys.argv[1:])
with (state / "events").open("a") as log:
    log.write("onex " + said + "\\n")
if said == "delegation off --json":
    if (state / "delegation.fails").exists():
        sys.exit(1)
    settings = pathlib.Path({claude!r}) / "settings.json"
    data = json.loads(settings.read_text())
    data["enabledPlugins"] = {{name: False for name in data["enabledPlugins"]}}
    settings.write_text(json.dumps(data) + "\\n")
    print(json.dumps({{"status": "off"}}))
"""


class Machine:
    """One home with an installer-installed onex, its uv and its PATH line."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.home = root / "home"
        self.state = root / "state"
        self.path = root / "path"
        self.env = self.home / ".local/share/uv/tools/omninode-onex"
        self.bin = self.home / ".local/bin"
        self.claude = self.home / ".claude"
        self.private_uv = self.home / ".local/share/omninode/uv/uv"
        site = self.env / "lib/python3.12/site-packages"
        for directory in (site, self.state, self.path, self.bin, self.claude):
            directory.mkdir(parents=True)
        info = site / f"omninode_onex-{VERSION}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Name: omninode-onex\nVersion: {VERSION}\n")
        (self.env / "uv-receipt.toml").write_text(
            '[tool]\nrequirements = [{ name = "omninode-onex" }]\n'
        )
        onex = self.env / "bin" / "onex"
        self._executable(
            onex,
            _FAKE_ONEX.format(
                python=sys.executable, state=str(self.state), claude=str(self.claude)
            ),
        )
        (self.bin / "onex").symlink_to(onex)
        uv = _FAKE_UV.format(
            python=sys.executable,
            state=str(self.state),
            env=str(self.env),
            launcher=str(self.bin / "onex"),
        )
        self._executable(self.private_uv, uv)
        self.rc = self.home / ".zshrc"
        self.rc.write_text(OWN + f'\n{START}\nexport PATH="{self.bin}:$PATH"\n{END}\n')
        self.onex_home = self.home / ".onex"
        self.onex_home.mkdir()
        for name, content in SETTINGS.items():
            (self.onex_home / name).write_bytes(content)
        self.record(uv=str(self.private_uv), path_file=str(self.rc))
        self.plugin(enabled=True)
        monkeypatch.setattr(sys, "prefix", str(self.env))
        monkeypatch.setenv("HOME", str(self.home))
        monkeypatch.setenv("PATH", str(self.path))
        monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.setattr(uninstall_cli, "_a_person_is_there", lambda: True)

    @staticmethod
    def _executable(path: Path, body: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        path.chmod(0o755)

    def record(self, **fields: str | None) -> None:
        """The record the installer writes of what it added."""
        (self.onex_home / "install-receipt.json").write_text(
            json.dumps({"schema": 1, "bin_dir": str(self.bin), **fields}, indent=2)
            + "\n"
        )

    def plugin(self, *, enabled: bool) -> None:
        (self.claude / "settings.json").write_text(
            json.dumps({"enabledPlugins": {"onex@omninode-tools": enabled}}) + "\n"
        )

    def dashboard_running(self) -> None:
        (self.onex_home / "dashboard.json").write_text(json.dumps({"pid": os.getpid()}))

    def events(self) -> list[str]:
        path = self.state / "events"
        return path.read_text().splitlines() if path.exists() else []

    def run(self, *args: str, stdin: str = "") -> Result:
        return CliRunner().invoke(
            uninstall_cli.uninstall_command, list(args), input=stdin
        )

    def untouched(self) -> bool:
        return (
            self.env.exists()
            and (self.bin / "onex").is_symlink()
            and self.private_uv.exists()
            and START in self.rc.read_text()
            and self.onex_home.exists()
            and json.loads((self.claude / "settings.json").read_text())[
                "enabledPlugins"
            ]["onex@omninode-tools"]
            is True
        )


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Machine:
    return Machine(tmp_path, monkeypatch)


def _screen(output: str) -> list[str]:
    return [" ".join(line.split()) for line in output.splitlines() if line.strip()]


def test_onex_uninstall_asks_once_and_keeps_settings(machine: Machine) -> None:
    machine.dashboard_running()
    result = machine.run(stdin="y\n")
    assert result.exit_code == 0, result.output
    screen = _screen(result.output)
    assert screen[0] == f"This removes onex {VERSION} from this computer."
    assert screen[1] == "Your settings and login in ~/.onex are kept."
    assert sum("Continue? [y/N]" in line for line in screen) == 1, screen
    assert "Uninstalling onex" in screen, screen
    assert screen[-2:] == [
        "onex is uninstalled. To install again:",
        "curl -fsSL https://dev.omninode.ai/install.sh | bash",
    ], screen
    assert not machine.env.exists()
    assert not (machine.bin / "onex").exists()
    assert not machine.private_uv.exists()
    assert machine.rc.read_text() == OWN, machine.rc.read_text()
    assert {
        name: (machine.onex_home / name).read_bytes() for name in SETTINGS
    } == SETTINGS
    events = machine.events()
    order = [
        events.index("onex delegation off --json"),
        events.index("onex dashboard stop"),
        events.index("uv tool uninstall omninode-onex"),
    ]
    assert order == sorted(order), events
    assert "onex logout" not in events


def test_onex_uninstall_declined_changes_nothing(machine: Machine) -> None:
    result = machine.run(stdin="n\n")
    assert result.exit_code == 0, result.output
    assert "Nothing was changed." in result.output
    assert machine.untouched()
    assert machine.events() == []


def test_onex_uninstall_all_signs_out_and_removes_settings(machine: Machine) -> None:
    result = machine.run("--all", "-y")
    assert result.exit_code == 0, result.output
    assert "Continue?" not in result.output
    assert not machine.onex_home.exists()
    assert not machine.env.exists()
    events = machine.events()
    assert events.index("onex logout") < events.index("uv tool uninstall omninode-onex")


def test_onex_uninstall_dry_run_lists_and_removes_nothing(machine: Machine) -> None:
    machine.dashboard_running()
    result = machine.run("--all", "--dry-run")
    assert result.exit_code == 0, result.output
    assert _screen(result.output) == [
        "Would remove:",
        "Claude Code delegation switched off",
        "onex dashboard stopped",
        f"onex {VERSION} ~/.local/share/uv/tools/omninode-onex",
        "uv (added by onex) ~/.local/share/omninode/uv",
        "PATH line ~/.zshrc",
        "settings and login ~/.onex (only with --all)",
        "Nothing was removed. Run without --dry-run to remove.",
    ], result.output
    assert machine.untouched()
    assert machine.events() == []


def test_onex_uninstall_dry_run_lists_only_what_is_there(machine: Machine) -> None:
    machine.plugin(enabled=False)
    machine.record(uv=None, path_file=None)
    result = machine.run("--dry-run")
    assert result.exit_code == 0, result.output
    assert _screen(result.output) == [
        "Would remove:",
        f"onex {VERSION} ~/.local/share/uv/tools/omninode-onex",
        "Nothing was removed. Run without --dry-run to remove.",
    ], result.output


def test_onex_uninstall_leaves_what_it_did_not_install(machine: Machine) -> None:
    """A uv and a PATH line the record does not name stay, as does a PATH line a
    person wrote; an install from before the record keeps its uv."""
    (machine.onex_home / "install-receipt.json").unlink()
    machine.rc.write_text(OWN)
    machine.private_uv.rename(machine.path / "uv")  # the person's own uv, on PATH
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    assert not machine.env.exists()
    assert (machine.path / "uv").exists()
    assert machine.rc.read_text() == OWN


@pytest.mark.parametrize("args", [(), ("--all",)], ids=["", "--all"])
def test_ac235_what_the_installer_added_for_tab_goes_with_onex(
    machine: Machine, args: tuple[str, ...]
) -> None:
    script = machine.onex_home / "completion.zsh"
    script.write_text("#compdef onex\n")
    fish = machine.home / ".config/fish/completions/onex.fish"
    fish.parent.mkdir(parents=True)
    fish.write_text("# Tab finishes onex's commands in fish. To set it up, run:\n")
    added = f'{TAB_START}\nif [ -f "{script}" ]; then . "{script}"; fi\n{TAB_END}\n'
    machine.rc.write_text(f"{machine.rc.read_text()}\n{added}")
    listed = machine.run("--dry-run")
    assert "Tab for onex commands ~/.zshrc" in _screen(listed.output), listed.output
    assert script.exists()
    assert added in machine.rc.read_text()
    result = machine.run("-y", *args)
    assert result.exit_code == 0, result.output
    assert machine.rc.read_text() == OWN
    assert not script.exists()
    assert not fish.exists()


def test_ac235_what_a_person_wrote_for_tab_stays(machine: Machine) -> None:
    own = OWN + "source ~/.onex.zsh\n"
    machine.rc.write_text(own)
    fish = machine.home / ".config/fish/completions/onex.fish"
    fish.parent.mkdir(parents=True)
    fish.write_text("complete -c onex -a mine\n")
    assert "Tab for" not in machine.run("--dry-run").output
    assert machine.run("-y").exit_code == 0
    assert machine.rc.read_text() == own
    assert fish.exists()


def test_onex_uninstall_removes_the_path_line_last(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC34's order ends with the PATH line: when it goes, delegation is off, the
    dashboard is stopped, and onex and the uv the installer added are gone."""
    machine.dashboard_running()
    seen: dict[str, object] = {}
    remove = HandlerOnexUninstall._remove_lines

    def watched(path: Path, start: str, end: str) -> None:
        seen.update(
            line=START in path.read_text(),
            onex=machine.env.exists(),
            uv=machine.private_uv.exists(),
            events=machine.events(),
        )
        remove(path, start, end)

    monkeypatch.setattr(HandlerOnexUninstall, "_remove_lines", staticmethod(watched))
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    assert seen["line"] is True, seen
    assert (seen["onex"], seen["uv"]) == (False, False), seen
    events = seen["events"]
    assert isinstance(events, list), seen
    for step in (
        "onex delegation off --json",
        "onex dashboard stop",
        "uv tool uninstall omninode-onex",
    ):
        assert step in events, seen
    assert machine.rc.read_text() == OWN


def test_onex_uninstall_leaves_a_python_it_did_not_install(machine: Machine) -> None:
    """AC34: never a Python it did not install, with --all too: the Python uv
    manages for the person and a Python on PATH both stay."""
    managed = (
        machine.home
        / ".local/share/uv/python/cpython-3.12.8-linux-x86_64-gnu/bin/python3.12"
    )
    managed.parent.mkdir(parents=True)
    managed.write_text("#!/bin/sh\nexit 0\n")
    on_path = machine.path / "python3"
    on_path.write_text("#!/bin/sh\nexit 0\n")
    on_path.chmod(0o755)
    result = machine.run("--all", "-y")
    assert result.exit_code == 0, result.output
    assert not machine.env.exists()
    assert managed.exists()
    assert on_path.exists()


def _pip_onex(home: Path) -> Path:
    """An onex installed with pip into a folder of its own, as the falsifier's control."""
    venv = home / "venvs" / "tools"
    info = venv / "lib/python3.12/site-packages" / "omninode_onex-0.0.3.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Name: omninode-onex\nVersion: 0.0.3\n")
    (info / "INSTALLER").write_text("pip\n")
    launcher = venv / "bin" / "onex"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("#!/bin/sh\nexit 0\n")
    launcher.chmod(0o755)
    return venv


def test_onex_uninstall_leaves_a_pip_installed_onex(machine: Machine) -> None:
    """AC34's falsifier: a pip-installed onex and a hand-written PATH line are
    controls that must stay while the installer's onex goes."""
    venv = _pip_onex(machine.home)
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    assert not machine.env.exists()
    assert (venv / "bin" / "onex").exists()
    assert (
        venv / "lib/python3.12/site-packages/omninode_onex-0.0.3.dist-info"
    ).exists()
    assert machine.rc.read_text() == OWN


def test_onex_uninstall_refuses_to_remove_a_pip_installed_onex(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AC34: run from a pip-installed onex, onex uninstall removes nothing."""
    venv = _pip_onex(machine.home)
    monkeypatch.setattr(sys, "prefix", str(venv))
    result = machine.run("-y")
    assert result.exit_code == 1, result.output
    assert "was not installed by the onex installer" in result.output
    assert machine.events() == []
    assert (venv / "bin" / "onex").exists()
    assert machine.untouched()


@pytest.mark.parametrize("receipt", [None, '{ name = "omnibase-core" }'])
def test_onex_uninstall_refuses_an_onex_the_installer_did_not_install(
    machine: Machine, receipt: str | None
) -> None:
    if receipt is None:
        (machine.env / "uv-receipt.toml").unlink()
    else:
        (machine.env / "uv-receipt.toml").write_text(
            f"[tool]\nrequirements = [{receipt}]\n"
        )
    result = machine.run("-y")
    assert result.exit_code == 1, result.output
    assert "was not installed by the onex installer" in result.output
    assert machine.events() == []
    assert machine.env.exists()
    assert START in machine.rc.read_text()


def test_onex_uninstall_stops_while_delegation_stays_on(machine: Machine) -> None:
    (machine.state / "delegation.fails").touch()
    result = machine.run("-y")
    assert result.exit_code == 1, result.output
    assert "Claude Code" in result.output
    assert "Nothing was removed." in result.output
    assert machine.untouched()
    assert machine.events() == ["onex delegation off --json"]


def test_onex_uninstall_needs_no_switch_when_delegation_is_off(
    machine: Machine,
) -> None:
    machine.plugin(enabled=False)
    (machine.state / "delegation.fails").touch()
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    assert not machine.env.exists()
    assert "onex delegation off --json" not in machine.events()


def test_onex_uninstall_without_a_terminal_needs_yes(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(uninstall_cli, "_a_person_is_there", lambda: False)
    result = machine.run()
    assert result.exit_code == 1, result.output
    assert "onex uninstall -y" in result.output
    assert machine.untouched()


def test_onex_uninstall_names_the_installers_address() -> None:
    """The line printed to install again is the installer's own address."""
    from omnimarket.nodes.node_onex_uninstall_effect.handlers import (
        handler_onex_uninstall,
    )

    root = Path(__file__).resolve().parents[3]
    pinned = json.loads((root / "packages/omninode-onex/installer.json").read_text())
    expected = f"curl -fsSL {pinned['install_url']} | bash"
    assert expected == handler_onex_uninstall.INSTALL_LINE


# ---- `onex uninstall` is reached through the onex group (AC34, amendment 7) ----------------
# omnibase_core's own package remover answers as `onex uninstall-package`, so omnimarket's
# entry point can own the name `uninstall` without ONEX_CORE_064_DUPLICATE_REGISTRATION.


def _onex(machine: Machine, *args: str) -> Result:
    from omnibase_core.cli.cli_commands import cli

    return CliRunner().invoke(cli, list(args))


def test_onex_group_runs_uninstall_dry_run(machine: Machine) -> None:
    result = _onex(machine, "uninstall", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "Would remove:" in result.output, result.output
    assert "Nothing was removed." in result.output, result.output
    assert machine.untouched()
    assert machine.events() == []


def test_onex_group_refuses_an_extra_argument_and_removes_nothing(
    machine: Machine,
) -> None:
    result = _onex(machine, "uninstall", "omnibase-core")
    assert result.exit_code == 2, result.output
    assert "No such command" not in result.output, result.output
    assert "unexpected extra argument" in result.output.lower(), result.output
    assert machine.untouched()
    assert machine.events() == []


def test_customer_help_lists_uninstall_and_hides_uninstall_package(
    machine: Machine, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_CLI_SHOW_ALL_COMMANDS", raising=False)
    listed = [
        line.split()[0]
        for line in _onex(machine, "--help").output.splitlines()
        if line.startswith("  ") and line.split()
    ]
    assert "uninstall" in listed, listed
    assert "uninstall-package" not in listed, listed


def test_uninstall_package_stays_reachable_by_name(machine: Machine) -> None:
    result = _onex(machine, "uninstall-package", "--help")
    assert result.exit_code == 0, result.output
    assert "No such command" not in result.output, result.output


# Review follow-ups (w7-r5 findings 4 and 5, still open at w7-r6) ---------------


def test_onex_uninstall_turns_off_the_older_onex_delegation_plugin_name(
    machine: Machine,
) -> None:
    """A Claude Code that still has the plugin under its older name,
    onex-delegation@onex-delegation-local, sends every prompt to onex; uninstall
    must switch delegation off first, as it does for onex@omninode-tools."""
    (machine.claude / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"onex-delegation@onex-delegation-local": True}})
        + "\n"
    )
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    events = machine.events()
    assert "onex delegation off --json" in events, events
    assert events.index("onex delegation off --json") < events.index(
        "uv tool uninstall omninode-onex"
    ), events


def test_onex_uninstall_does_not_match_another_plugin_that_starts_with_onex(
    machine: Machine,
) -> None:
    """Only the onex plugin's own names count: a plugin called onexample is not it."""
    (machine.claude / "settings.json").write_text(
        json.dumps({"enabledPlugins": {"onexample@somewhere": True}}) + "\n"
    )
    (machine.state / "delegation.fails").touch()
    result = machine.run("-y")
    assert result.exit_code == 0, result.output
    assert "onex delegation off --json" not in machine.events()


def test_a_dumb_terminal_is_no_terminal_for_uninstall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """TERM=dumb cannot show the question, so uninstall needs -y there, the same
    rule onex update follows (OMN-25070 0.0.4, B2)."""
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setenv("TERM", "xterm-256color")
    assert uninstall_cli._a_person_is_there() is True
    monkeypatch.setenv("TERM", "dumb")
    assert uninstall_cli._a_person_is_there() is False
